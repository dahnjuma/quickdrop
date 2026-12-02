"""Scheduled upkeep. Run every few minutes:  python -m app.housekeeping --loop
 - frees unpaid storage holds and refunds reservations nobody turned up for
 - asks Safaricom about payments whose callback never arrived, and expires stale prompts
 - reminds customers an hour before stored goods pass their paid period
 - deletes proof photos, chat messages and old notifications after their retention period (privacy)"""
import argparse
import logging
import time
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import config, payment_service, photos
from .db import SessionLocal
from .models import Dispute, Errand, Message, Notification, Payment, ProofPhoto, StorageBooking, utcnow
from .notify import notify
from .routers.storage import expire_stale

log = logging.getLogger("quickdrop.housekeeping")


def run_once(db: Session) -> dict:
    now = utcnow()
    stats = {"payments_checked": 0, "reminders": 0, "photos_deleted": 0, "messages_deleted": 0, "notifications_deleted": 0}
    for p in db.scalars(select(Payment).where(Payment.direction == "in", Payment.status == "pending")).all():
        payment_service.refresh(db, p)
        stats["payments_checked"] += 1
    expire_stale(db)

    for b in db.scalars(select(StorageBooking).where(StorageBooking.status == "checked_in", StorageBooking.reminder_sent.is_(False),
                                                     StorageBooking.ends_at <= now + timedelta(hours=1))).all():
        notify(db, b.customer_id, "storage_reminder", "Storage ends soon",
               "Your paid storage period ends within an hour. After that, extra days are charged at the daily rate.", "#/storage", text_message=True)
        b.reminder_sent = True
        stats["reminders"] += 1

    cutoff = now - timedelta(days=config.PHOTO_RETENTION_DAYS)
    for ph in db.scalars(select(ProofPhoto).where(ProofPhoto.created_at < cutoff)).all():
        e = db.get(Errand, ph.errand_id)
        open_dispute = db.scalar(select(Dispute.id).where(Dispute.errand_id == ph.errand_id, Dispute.status == "open"))
        if e and e.status in ("completed", "cancelled") and not open_dispute:
            photos.remove(ph.filename)
            db.delete(ph)
            stats["photos_deleted"] += 1
    res = db.execute(delete(Message).where(Message.created_at < now - timedelta(days=config.CHAT_RETENTION_DAYS)))
    stats["messages_deleted"] = res.rowcount or 0
    res = db.execute(delete(Notification).where(Notification.created_at < now - timedelta(days=config.NOTIFICATION_RETENTION_DAYS)))
    stats["notifications_deleted"] = res.rowcount or 0
    db.commit()
    return stats


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", action="store_true", help="run forever, every 5 minutes")
    ap.add_argument("--interval", type=int, default=300)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    while True:
        with SessionLocal() as db:
            log.info("housekeeping: %s", run_once(db))
        if not a.loop:
            break
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
