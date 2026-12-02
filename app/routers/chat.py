from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..models import Errand, Message, Notification, User, utcnow
from ..notify import notify

router = APIRouter(prefix="/api/errands", tags=["chat"])
MAX_PER_MINUTE = 20


class MessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=500)


def _chat_errand(db: Session, errand_id: int, user: User, writing: bool) -> Errand:
    e = db.get(Errand, errand_id)
    if not e or user.id not in (e.customer_id, e.runner_id):
        raise HTTPException(404, "Errand not found.")
    if not e.runner_id or e.status in ("open",):
        raise HTTPException(409, "Chat opens once a bid has been accepted.")
    if writing:
        ended = e.status == "cancelled" or (e.status == "completed" and e.completed_at and utcnow() - e.completed_at > timedelta(hours=24))
        if ended:
            raise HTTPException(409, "This chat is closed.")
    return e


@router.get("/{errand_id}/messages")
def list_messages(errand_id: int, after: int = 0, user: User = Depends(current_user), db: Session = Depends(get_db)):
    e = _chat_errand(db, errand_id, user, writing=False)
    rows = db.scalars(select(Message).where(Message.errand_id == e.id, Message.id > after).order_by(Message.id).limit(200)).all()
    return [{"id": m.id, "mine": m.sender_id == user.id, "from": "You" if m.sender_id == user.id else
             (e.runner.display_name if m.sender_id == e.runner_id else e.customer.display_name),
             "body": m.body, "at": m.created_at.isoformat() + "Z"} for m in rows]


@router.post("/{errand_id}/messages", status_code=201)
def send_message(errand_id: int, body: MessageIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    e = _chat_errand(db, errand_id, user, writing=True)
    recent = db.scalar(select(func.count(Message.id)).where(Message.sender_id == user.id, Message.created_at > utcnow() - timedelta(minutes=1)))
    if recent >= MAX_PER_MINUTE:
        raise HTTPException(429, "You are sending messages too quickly. Please wait a moment.")
    text = body.body.strip()
    if not text:
        raise HTTPException(422, "Write a message first.")
    m = Message(errand_id=e.id, sender_id=user.id, body=text)
    db.add(m)
    other = e.runner_id if user.id == e.customer_id else e.customer_id
    # one unread "new message" notification per errand, so a busy chat does not flood the inbox
    if not db.scalar(select(Notification.id).where(Notification.user_id == other, Notification.kind == "message",
                                                   Notification.read.is_(False), Notification.link == "#/errands")):
        notify(db, other, "message", "New message", f"New message about “{e.title}”.", "#/errands")
    db.commit()
    return {"id": m.id}
