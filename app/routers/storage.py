import math
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config, payment_service, pricing
from ..db import get_db
from ..deps import require_role
from ..models import Depot, StorageBooking, StorageUnit, User, utcnow
from ..notify import notify
from ..schemas import BookingIn, CheckInIn, ReleaseIn
from ..security import derive_pin, pin_ok

router = APIRouter(prefix="/api/storage", tags=["storage"])

PENDING_HOLD = timedelta(minutes=15)      # time to complete payment
RESERVATION_HOLD = timedelta(hours=2)     # time to arrive and check in after paying
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no look-alike characters


def _busy(b: StorageBooking, now) -> bool:
    if b.status == "checked_in":
        return True  # the goods are physically there until released
    return b.status in ("pending_payment", "confirmed") and b.ends_at > now


def expire_stale(db: Session) -> None:
    """Free unpaid holds and refund reservations nobody turned up for. Also run by the housekeeping worker."""
    now = utcnow()
    for b in db.scalars(select(StorageBooking).where(StorageBooking.status.in_(("pending_payment", "confirmed")),
                                                      StorageBooking.ends_at <= now)).all():
        if b.status == "pending_payment":
            # An M-Pesa prompt may still be open: only free the unit if no payment is in flight.
            if payment_service.pending_charge(db, "storage", b.id):
                continue
            b.status = "cancelled"
        else:
            payment_service.send_payout(db, "storage_refund", b.id, b.customer_id, b.fee, "QuickDrop refund")
            b.status = "expired"
            notify(db, b.customer_id, "storage_expired", "Reservation ended", f"You did not check in within 2 hours, so KES {b.fee:,} is being refunded.", "#/storage")
    db.commit()


def availability(db: Session, depot_id: int) -> dict:
    expire_stale(db)
    now = utcnow()
    units = db.scalars(select(StorageUnit).where(StorageUnit.depot_id == depot_id)).all()
    busy_ids = {b.unit_id for b in db.scalars(select(StorageBooking).where(
        StorageBooking.unit_id.in_([u.id for u in units] or [0]))).all() if _busy(b, now)}
    out = {s: 0 for s in pricing.STORAGE_TARIFF}
    for u in units:
        if u.id not in busy_ids:
            out[u.size] += 1
    return out


def _booking_out(b: StorageBooking) -> dict:
    return {"id": b.id, "booking_code": b.booking_code, "status": b.status, "size": b.size, "hours": b.hours,
            "fee": b.fee, "additional_fees": 0, "declared_value": b.declared_value,
            "depot": b.unit.depot.name, "unit": b.unit.label, "hold_until": b.ends_at.isoformat() + "Z"}


def _mine(db: Session, booking_id: int, user: User) -> StorageBooking:
    b = db.get(StorageBooking, booking_id)
    if not b or b.customer_id != user.id:
        raise HTTPException(404, "Booking not found.")
    return b


@router.post("/bookings", status_code=201)
def create_booking(body: BookingIn, user: User = Depends(require_role("customer")), db: Session = Depends(get_db)):
    if not body.confirm_allowed_items:
        raise HTTPException(422, "Please confirm that you are not storing any prohibited items.")
    depot = db.get(Depot, body.depot_id)
    if not depot:
        raise HTTPException(404, "Depot not found.")
    expire_stale(db)
    now = utcnow()
    units = db.scalars(select(StorageUnit).where(StorageUnit.depot_id == depot.id, StorageUnit.size == body.size)).all()
    busy_ids = {b.unit_id for b in db.scalars(select(StorageBooking).where(
        StorageBooking.unit_id.in_([u.id for u in units] or [0]))).all() if _busy(b, now)}
    free = [u for u in units if u.id not in busy_ids]
    if not free:
        raise HTTPException(409, "No units of that size are free at this depot right now.")
    quote = pricing.storage_fee(body.size, body.hours)
    b = StorageBooking(customer_id=user.id, unit_id=free[0].id, size=body.size, hours=body.hours, fee=quote["fee"],
                       booking_code="".join(secrets.choice(CODE_ALPHABET) for _ in range(8)),
                       declared_value=body.declared_value, items_description=body.items_description.strip(),
                       starts_at=now, ends_at=now + PENDING_HOLD)
    db.add(b)
    db.commit()
    return _booking_out(b) | {"message": "Unit held for 15 minutes while you pay. You pay exactly the fee shown."}


@router.post("/bookings/{booking_id}/pay")
def pay_booking(booking_id: int, user: User = Depends(require_role("customer")), db: Session = Depends(get_db)):
    b = _mine(db, booking_id, user)
    if b.status != "pending_payment":
        raise HTTPException(409, "This booking can no longer be paid. Please make a new booking.")
    p = payment_service.pending_charge(db, "storage", b.id) or payment_service.start_charge(db, user, "storage", b.id, b.fee)
    payment_service.refresh(db, p)
    if p.status == "failed":
        raise HTTPException(402, payment_service.public(p)["message"])
    return payment_service.public(p) | {"booking_id": b.id}


@router.get("/bookings/{booking_id}/access")
def booking_access(booking_id: int, user: User = Depends(require_role("customer")), db: Session = Depends(get_db)):
    b = _mine(db, booking_id, user)
    if b.status not in ("confirmed", "checked_in") or not b.pin_salt:
        raise HTTPException(404, "No access PIN is available for this booking.")
    return {"booking_code": b.booking_code, "access_pin": derive_pin("storage", b.id, b.pin_salt),
            "message": "Bring your booking code and this PIN. If you have not checked in within 2 hours of paying, "
                       "the reservation ends and you are refunded in full."}


@router.get("/bookings/mine")
def my_bookings(user: User = Depends(require_role("customer")), db: Session = Depends(get_db)):
    expire_stale(db)
    rows = db.scalars(select(StorageBooking).where(StorageBooking.customer_id == user.id).order_by(StorageBooking.id.desc())).all()
    out = []
    for b in rows:
        item = _booking_out(b)
        if b.status == "checked_in":
            item["overstay_due"] = _overstay(b)["fee"]
            item["paid_until"] = b.ends_at.isoformat() + "Z"
        out.append(item)
    return out


@router.post("/bookings/{booking_id}/cancel")
def cancel_booking(booking_id: int, user: User = Depends(require_role("customer")), db: Session = Depends(get_db)):
    b = _mine(db, booking_id, user)
    refund = None
    if b.status == "pending_payment":
        b.status = "cancelled"  # a prompt approved later is refunded automatically
    elif b.status == "confirmed":
        refund = payment_service.send_payout(db, "storage_refund", b.id, user.id, b.fee, "QuickDrop refund")
        b.status = "cancelled"
    else:
        raise HTTPException(409, "This booking cannot be cancelled because the goods have been checked in or it has ended.")
    db.commit()
    return {"status": b.status, "refunded_kes": b.fee if refund else 0, "refund_status": refund.status if refund else None}


def _overstay(b: StorageBooking) -> dict:
    now = utcnow()
    if b.status != "checked_in" or now <= b.ends_at:
        return {"days": 0, "fee": 0}
    days = math.ceil((now - b.ends_at).total_seconds() / 86400)
    return {"days": days, "fee": days * pricing.STORAGE_TARIFF[b.size]["per_day"]}


@router.post("/bookings/{booking_id}/pay-overstay")
def pay_overstay(booking_id: int, user: User = Depends(require_role("customer")), db: Session = Depends(get_db)):
    b = _mine(db, booking_id, user)
    due = _overstay(b)
    if not due["fee"]:
        raise HTTPException(409, "Nothing is due on this booking.")
    p = payment_service.pending_charge(db, "overstay", b.id) or payment_service.start_charge(db, user, "overstay", b.id, due["fee"])
    payment_service.refresh(db, p)
    if p.status == "failed":
        raise HTTPException(402, payment_service.public(p)["message"])
    return payment_service.public(p) | {"days": due["days"]}


@router.post("/attendant/check-in")
def check_in(body: CheckInIn, user: User = Depends(require_role("attendant", "admin")), db: Session = Depends(get_db)):
    expire_stale(db)
    b = db.scalar(select(StorageBooking).where(StorageBooking.booking_code == body.booking_code.upper().strip()))
    if not b or b.status != "confirmed":
        raise HTTPException(404, "No active reservation found for that code.")
    b.status, b.ends_at = "checked_in", utcnow() + timedelta(hours=b.hours)
    notify(db, b.customer_id, "checked_in", "Goods checked in", "Your goods are in storage. The paid period has started.", "#/storage")
    db.commit()
    customer = db.get(User, b.customer_id)
    return {"unit": b.unit.label, "depot": b.unit.depot.name, "size": b.size, "declared_value": b.declared_value,
            "items_description": b.items_description, "customer": customer.display_name,
            "paid_until": b.ends_at.isoformat() + "Z",
            "reminder": "Photograph the goods, apply a tamper-evident tag, and check against the prohibited items list."}


@router.post("/attendant/release")
def release(body: ReleaseIn, user: User = Depends(require_role("attendant", "admin")), db: Session = Depends(get_db)):
    b = db.scalar(select(StorageBooking).where(StorageBooking.booking_code == body.booking_code.upper().strip()))
    if not b or b.status != "checked_in":
        raise HTTPException(404, "No checked-in goods found for that code.")
    if b.pin_attempts >= config.PIN_MAX_ATTEMPTS:
        raise HTTPException(423, "Too many wrong PINs for this booking. Ask the customer to contact support.")
    if not pin_ok("storage", b.id, b.pin_salt, body.pin):
        b.pin_attempts += 1
        db.commit()
        raise HTTPException(422, f"That PIN is not correct. {config.PIN_MAX_ATTEMPTS - b.pin_attempts} attempt(s) left.")
    due = _overstay(b)
    if due["fee"]:
        raise HTTPException(402, f"The paid period has ended. The customer must pay KES {due['fee']:,} "
                                 f"({due['days']} extra day(s) at the daily rate) in the app before the goods are released.")
    b.status = "collected"
    notify(db, b.customer_id, "collected", "Goods collected", "Your goods have been released. Thank you.", "#/storage")
    db.commit()
    return {"status": "collected", "unit": b.unit.label}
