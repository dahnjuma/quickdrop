import json

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import config
from ..db import get_db
from ..deps import current_user
from .. import photos as photo_files
from ..models import (Bid, ConsentRecord, DeletionRequest, Errand, LedgerEntry, Message, Notification, Payment,
                      ProofPhoto, Rating, StorageBooking, User, utcnow)
from ..schemas import ConsentIn, DeleteIn, ProfileIn
from ..security import verify_password
from .auth import user_out

router = APIRouter(prefix="/api/me", tags=["privacy"])


@router.patch("")
def update_profile(body: ProfileIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Right to rectification."""
    if body.full_name:
        user.full_name = body.full_name.strip()
    if body.clear_email:
        user.email, user.marketing_email_opt_in = None, False
    elif body.email:
        user.email = body.email
    db.commit()
    return user_out(user)


@router.put("/consents")
def update_consents(body: ConsentIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Withdrawing consent is exactly as easy as giving it: one call, no questions."""
    if body.marketing_email_opt_in and not user.email:
        raise HTTPException(422, "Add an email address first if you want to receive offers by email.")
    user.marketing_email_opt_in = body.marketing_email_opt_in
    db.add(ConsentRecord(user_id=user.id, purpose="marketing_email", document_version=config.DOC_VERSIONS["privacy"],
                         granted=body.marketing_email_opt_in))
    db.commit()
    return user_out(user)


@router.get("/data")
def export_data(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Right of access / data portability: everything we hold about you, as JSON."""
    iso = lambda d: d.isoformat() + "Z" if d else None  # noqa: E731
    data = {
        "exported_at": iso(utcnow()),
        "profile": {"full_name": user.full_name, "phone": user.phone, "email": user.email, "role": user.role,
                    "marketing_email_opt_in": user.marketing_email_opt_in, "created_at": iso(user.created_at)},
        "consents": [{"purpose": c.purpose, "document_version": c.document_version, "granted": c.granted, "at": iso(c.created_at)}
                     for c in db.scalars(select(ConsentRecord).where(ConsentRecord.user_id == user.id))],
        "errands": [{"id": e.id, "title": e.title, "description": e.description, "pickup": e.pickup_text,
                     "dropoff": e.dropoff_text, "status": e.status, "agreed_price_kes": e.agreed_price,
                     "created_at": iso(e.created_at), "your_role": "customer" if e.customer_id == user.id else "runner"}
                    for e in db.scalars(select(Errand).where((Errand.customer_id == user.id) | (Errand.runner_id == user.id)))],
        "bids": [{"errand_id": b.errand_id, "price_kes": b.price, "status": b.status}
                 for b in db.scalars(select(Bid).where(Bid.runner_id == user.id))],
        "storage_bookings": [{"booking_code": b.booking_code, "size": b.size, "hours": b.hours, "fee_kes": b.fee,
                              "status": b.status, "declared_value_kes": b.declared_value,
                              "items_description": b.items_description, "created_at": iso(b.created_at)}
                             for b in db.scalars(select(StorageBooking).where(StorageBooking.customer_id == user.id))],
        "ratings_given": [{"errand_id": r.errand_id, "stars": r.stars, "comment": r.comment}
                          for r in db.scalars(select(Rating).where(Rating.rater_id == user.id))],
        "ratings_received": [{"errand_id": r.errand_id, "stars": r.stars, "comment": r.comment}
                             for r in db.scalars(select(Rating).where(Rating.ratee_id == user.id))],
        "notifications": [{"title": n.title, "body": n.body, "at": iso(n.created_at)}
                          for n in db.scalars(select(Notification).where(Notification.user_id == user.id))],
        "chat_messages_sent": [{"errand_id": m.errand_id, "body": m.body, "at": iso(m.created_at)}
                               for m in db.scalars(select(Message).where(Message.sender_id == user.id))],
        "proof_photos": [{"errand_id": ph.errand_id, "kind": ph.kind, "taken_at": iso(ph.created_at),
                          "note": "The image files are not included here. Ask us if you want copies."}
                         for ph in db.scalars(select(ProofPhoto).join(Errand, Errand.id == ProofPhoto.errand_id)
                                              .where((Errand.customer_id == user.id) | (Errand.runner_id == user.id)))],
        "payments": [{"kind": l.kind, "amount_kes": l.amount, "receipt": l.provider_receipt, "at": iso(l.created_at)}
                     for l in db.scalars(select(LedgerEntry).where(LedgerEntry.user_id == user.id))],
    }
    return Response(json.dumps(data, indent=2), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="quickdrop-my-data.json"'})


@router.post("/delete")
def delete_account(body: DeleteIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Right to erasure. Personal details are removed; payment records are kept without them."""
    if not verify_password(body.password, user.password_hash):
        raise HTTPException(403, "Password is not correct.")
    live_errands = db.scalars(select(Errand).where(
        ((Errand.customer_id == user.id) | (Errand.runner_id == user.id)),
        Errand.status.in_(("awaiting_payment", "in_progress", "picked_up", "disputed")))).all()
    live_bookings = db.scalars(select(StorageBooking).where(
        StorageBooking.customer_id == user.id, StorageBooking.status.in_(("confirmed", "checked_in")))).all()
    in_flight = db.scalars(select(Payment).where(Payment.user_id == user.id, Payment.status == "pending")).all()
    if live_errands or live_bookings or in_flight:
        raise HTTPException(409, "You still have errands or storage in progress. Please finish or cancel them first, "
                                 "then delete your account.")
    for e in db.scalars(select(Errand).where(Errand.customer_id == user.id)):
        if e.status == "open":
            e.status = "cancelled"
        e.description, e.pickup_text, e.dropoff_text = "", "[removed]", "[removed]"
    for b in db.scalars(select(StorageBooking).where(StorageBooking.customer_id == user.id)):
        b.items_description = ""
    for r in db.scalars(select(Rating).where((Rating.rater_id == user.id) | (Rating.ratee_id == user.id))):
        r.comment = None
        if r.rater_id == user.id:
            r.rater_id = None
    for m in db.scalars(select(Message).where(Message.sender_id == user.id)):
        m.body, m.sender_id = "[removed]", None
    my_errand_ids = [e.id for e in db.scalars(select(Errand).where(Errand.customer_id == user.id))]
    for ph in db.scalars(select(ProofPhoto).where(ProofPhoto.errand_id.in_(my_errand_ids or [0]))):
        photo_files.remove(ph.filename)  # photos on a customer's own errands go with the customer
        db.delete(ph)
    for ph in db.scalars(select(ProofPhoto).where(ProofPhoto.uploader_id == user.id)):
        ph.uploader_id = None
    db.execute(delete(Notification).where(Notification.user_id == user.id))
    db.execute(delete(Bid).where(Bid.runner_id == user.id, Bid.status == "pending"))
    db.execute(delete(ConsentRecord).where(ConsentRecord.user_id == user.id))
    user.full_name, user.phone, user.email, user.password_hash = "Deleted user", None, None, None
    user.runner_verified, user.verification_ref, user.marketing_email_opt_in = False, None, False
    user.deleted_at = utcnow()
    db.add(DeletionRequest(completed_at=utcnow()))
    db.commit()
    return {"message": "Your account and personal details have been deleted. Payment records are kept without your "
                       "name or phone number, because we must keep accounting records."}
