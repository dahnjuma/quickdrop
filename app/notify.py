"""One place that creates notifications: in-app always; email if the user gave an address (service messages only);
SMS only for the few events that matter when the app is closed. Bodies never contain PINs or phone numbers."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import emailer, sms
from .models import Notification, User


def notify(db: Session, user_id: int | None, kind: str, title: str, body: str, link: str | None = None,
           text_message: bool = False) -> None:
    user = db.get(User, user_id) if user_id else None
    if not user or user.deleted_at:
        return
    db.add(Notification(user_id=user.id, kind=kind, title=title[:120], body=body[:300], link=link))
    if user.email:
        emailer.send_transactional(user, title, body)
    if text_message and user.phone:
        sms.send(user.phone, f"QuickDrop: {title}")


def notify_admins(db: Session, kind: str, title: str, body: str, link: str | None = None) -> None:
    for admin in db.scalars(select(User).where(User.role == "admin", User.deleted_at.is_(None))):
        notify(db, admin.id, kind, title, body, link)
