from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import config, payment_service, pricing
from ..db import get_db
from ..deps import current_user, require_role
from ..models import Bid, Dispute, Errand, LedgerEntry, ProofPhoto, Rating, User, utcnow
from ..notify import notify, notify_admins
from ..schemas import AcceptIn, BidIn, DisputeIn, ErrandIn, PinIn, RatingIn
from ..security import derive_pin, pin_ok

router = APIRouter(prefix="/api/errands", tags=["errands"])


def runner_stats(db: Session, runner_id: int) -> dict:
    avg, count = db.execute(select(func.avg(Rating.stars), func.count(Rating.id)).where(Rating.ratee_id == runner_id)).one()
    done = db.scalar(select(func.count(Errand.id)).where(Errand.runner_id == runner_id, Errand.status == "completed"))
    return {"average_rating": round(float(avg), 1) if avg else None, "rating_count": count, "completed_errands": done}


def errand_out(e: Errand, viewer: User) -> dict:
    out = {"id": e.id, "title": e.title, "description": e.description, "pickup": e.pickup_text,
           "dropoff": e.dropoff_text, "pickup_zone": e.pickup_zone, "dropoff_zone": e.dropoff_zone,
           "weight_kg": e.weight_kg, "offered_price": e.offered_price, "status": e.status,
           "customer": e.customer.display_name, "runner": e.runner.display_name if e.runner else None,
           "created_at": e.created_at.isoformat() + "Z"}
    if e.agreed_price is not None:
        out["agreed_price"] = e.agreed_price
        out["fees"] = pricing.fee_breakdown(e.agreed_price)
        if viewer.id == e.customer_id:
            out["fees"]["note"] = "You pay the agreed price only. The commission comes out of the runner's payout."
    return out


def _errand(db: Session, errand_id: int) -> Errand:
    e = db.get(Errand, errand_id)
    if not e:
        raise HTTPException(404, "Errand not found.")
    return e


def _own(e: Errand, user: User):
    if user.id not in (e.customer_id, e.runner_id):
        raise HTTPException(404, "Errand not found.")


@router.post("", status_code=201)
def create_errand(body: ErrandIn, user: User = Depends(require_role("customer")), db: Session = Depends(get_db)):
    if not body.confirm_allowed_items:
        raise HTTPException(422, "Please confirm that the item is not on the prohibited items list.")
    e = Errand(customer_id=user.id, title=body.title.strip(), description=body.description.strip(),
               pickup_text=body.pickup_text.strip(), dropoff_text=body.dropoff_text.strip(),
               pickup_zone=body.pickup_zone, dropoff_zone=body.dropoff_zone, weight_kg=body.weight_kg,
               offered_price=body.offered_price)
    db.add(e)
    db.commit()
    guide = pricing.suggest_price(e.pickup_zone, e.dropoff_zone, e.weight_kg)
    out = errand_out(e, user)
    out["price_guide"] = guide
    out["below_guide"] = e.offered_price < guide["band_low"]
    return out


@router.get("/mine")
def my_errands(user: User = Depends(current_user), db: Session = Depends(get_db)):
    col = Errand.customer_id if user.role == "customer" else Errand.runner_id
    rows = db.scalars(select(Errand).where(col == user.id).order_by(Errand.id.desc())).all()
    photo_counts = dict(db.execute(select(ProofPhoto.errand_id, func.count(ProofPhoto.id))
                                   .where(ProofPhoto.errand_id.in_([e.id for e in rows] or [0])).group_by(ProofPhoto.errand_id)).all())
    return [errand_out(e, user) | {"bid_count": len(e.bids), "photo_count": photo_counts.get(e.id, 0)} for e in rows]


@router.get("/open")
def open_errands(user: User = Depends(require_role("runner")), db: Session = Depends(get_db)):
    if not user.runner_verified:
        raise HTTPException(403, "Your runner account is waiting for verification. You can bid once it is approved.")
    rows = db.scalars(select(Errand).where(Errand.status == "open").order_by(Errand.id.desc())).all()
    mine = {b.errand_id: b.price for b in db.scalars(select(Bid).where(Bid.runner_id == user.id)).all()}
    return [errand_out(e, user) | {"price_guide": pricing.suggest_price(e.pickup_zone, e.dropoff_zone, e.weight_kg),
                                   "my_bid": mine.get(e.id)} for e in rows]


@router.post("/{errand_id}/bids", status_code=201)
def place_bid(errand_id: int, body: BidIn, user: User = Depends(require_role("runner")), db: Session = Depends(get_db)):
    if not user.runner_verified:
        raise HTTPException(403, "Your runner account is waiting for verification.")
    e = _errand(db, errand_id)
    if e.status != "open":
        raise HTTPException(409, "This errand is no longer open for bids.")
    if db.scalar(select(Bid).where(Bid.errand_id == e.id, Bid.runner_id == user.id)):
        raise HTTPException(409, "You have already placed a bid on this errand.")
    db.add(Bid(errand_id=e.id, runner_id=user.id, price=body.price))
    notify(db, e.customer_id, "bid", "New bid", f"{user.display_name} bid KES {body.price:,} on “{e.title}”.", "#/errands")
    db.commit()
    return {"bid": body.price, "you_would_earn": pricing.fee_breakdown(body.price)}


@router.get("/{errand_id}/bids")
def list_bids(errand_id: int, user: User = Depends(require_role("customer")), db: Session = Depends(get_db)):
    e = _errand(db, errand_id)
    if e.customer_id != user.id:
        raise HTTPException(404, "Errand not found.")
    return [{"bid_id": b.id, "price": b.price, "status": b.status, "runner": b.runner.display_name,
             **runner_stats(db, b.runner_id)} for b in sorted(e.bids, key=lambda b: b.price)]


@router.post("/{errand_id}/accept")
def accept_bid(errand_id: int, body: AcceptIn, user: User = Depends(require_role("customer")), db: Session = Depends(get_db)):
    e = _errand(db, errand_id)
    if e.customer_id != user.id:
        raise HTTPException(404, "Errand not found.")
    bid = db.get(Bid, body.bid_id)
    if e.status != "open" or not bid or bid.errand_id != e.id:
        raise HTTPException(409, "This bid can no longer be accepted.")
    fees = pricing.fee_breakdown(bid.price)
    e.runner_id, e.agreed_price = bid.runner_id, bid.price
    e.commission, e.runner_payout = fees["platform_commission"], fees["runner_payout"]
    e.status = "awaiting_payment"
    for b in e.bids:
        b.status = "accepted" if b.id == bid.id else "rejected"
    notify(db, bid.runner_id, "bid_accepted", "Your bid was accepted", f"“{e.title}”: waiting for the customer to pay.", "#/errands")
    db.commit()
    return errand_out(e, user)


@router.post("/{errand_id}/pay")
def pay(errand_id: int, user: User = Depends(require_role("customer")), db: Session = Depends(get_db)):
    """Starts the M-Pesa prompt on the customer's phone. The errand only becomes 'paid' when M-Pesa confirms."""
    e = _errand(db, errand_id)
    if e.customer_id != user.id:
        raise HTTPException(404, "Errand not found.")
    if e.status != "awaiting_payment":
        raise HTTPException(409, "This errand is not waiting for payment.")
    p = payment_service.pending_charge(db, "errand", e.id) or payment_service.start_charge(db, user, "errand", e.id, e.agreed_price)
    payment_service.refresh(db, p)
    if p.status == "failed":
        raise HTTPException(402, payment_service.public(p)["message"])
    return payment_service.public(p)


@router.get("/{errand_id}/pin")
def delivery_pin(errand_id: int, user: User = Depends(require_role("customer")), db: Session = Depends(get_db)):
    e = _errand(db, errand_id)
    if e.customer_id != user.id or e.status not in ("in_progress", "picked_up") or not e.pin_salt:
        raise HTTPException(404, "No delivery PIN is available for this errand.")
    return {"delivery_pin": derive_pin("errand", e.id, e.pin_salt),
            "message": "Give this PIN only to the person receiving the item, never to anyone by chat or phone."}


@router.post("/{errand_id}/pickup")
def pickup(errand_id: int, user: User = Depends(require_role("runner")), db: Session = Depends(get_db)):
    e = _errand(db, errand_id)
    if e.runner_id != user.id or e.status != "in_progress":
        raise HTTPException(409, "You cannot mark this errand as picked up.")
    e.status = "picked_up"
    notify(db, e.customer_id, "picked_up", "Item collected", f"{user.display_name} has collected “{e.title}”.", "#/errands", text_message=True)
    db.commit()
    return errand_out(e, user)


@router.post("/{errand_id}/complete")
def complete(errand_id: int, body: PinIn, user: User = Depends(require_role("runner")), db: Session = Depends(get_db)):
    e = _errand(db, errand_id)
    if e.runner_id != user.id or e.status != "picked_up":
        raise HTTPException(409, "This errand cannot be completed yet. Mark it as picked up first.")
    if e.pin_attempts >= config.PIN_MAX_ATTEMPTS:
        raise HTTPException(423, "Too many wrong PINs. Please report a problem so our team can help.")
    if not pin_ok("errand", e.id, e.pin_salt, body.pin):
        e.pin_attempts += 1
        db.commit()
        left = config.PIN_MAX_ATTEMPTS - e.pin_attempts
        raise HTTPException(422, f"That PIN is not correct. {left} attempt(s) left.")
    if config.PROOF_PHOTO_REQUIRED and not db.scalar(select(ProofPhoto.id).where(ProofPhoto.errand_id == e.id, ProofPhoto.kind == "delivery")):
        raise HTTPException(409, "Please add a photo of the delivered item first.")
    e.status, e.completed_at = "completed", utcnow()
    db.add(LedgerEntry(kind="errand_commission", ref_type="errand", ref_id=e.id, amount=e.commission))
    payout = payment_service.send_payout(db, "errand_payout", e.id, user.id, e.runner_payout, "QuickDrop errand")
    notify(db, e.customer_id, "delivered", "Delivered", f"“{e.title}” was delivered. Please rate your runner.", "#/errands", text_message=True)
    db.commit()
    return errand_out(e, user) | {"payout_status": payout.status}


@router.post("/{errand_id}/cancel")
def cancel(errand_id: int, user: User = Depends(require_role("customer")), db: Session = Depends(get_db)):
    e = _errand(db, errand_id)
    if e.customer_id != user.id:
        raise HTTPException(404, "Errand not found.")
    refund = None
    if e.status in ("open", "awaiting_payment"):
        pass  # nothing was charged (an open M-Pesa prompt that is approved later is refunded automatically)
    elif e.status == "in_progress":
        refund = payment_service.send_payout(db, "errand_refund", e.id, user.id, e.agreed_price, "QuickDrop refund")
    else:
        raise HTTPException(409, "This errand can no longer be cancelled automatically because the item has been collected. "
                                 "If something went wrong, open a dispute and we will review it.")
    for b in e.bids:
        b.status = "rejected"
    was_assigned = e.runner_id
    e.status = "cancelled"
    if was_assigned:
        notify(db, was_assigned, "cancelled", "Errand cancelled", f"The customer cancelled “{e.title}”.", "#/errands")
    db.commit()
    return {"status": "cancelled", "refunded_kes": e.agreed_price if refund else 0, "refund_status": refund.status if refund else None}


@router.post("/{errand_id}/dispute", status_code=201)
def open_dispute(errand_id: int, body: DisputeIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    e = _errand(db, errand_id)
    _own(e, user)
    recent = e.status == "completed" and e.completed_at and utcnow() - e.completed_at < timedelta(hours=24)
    locked = e.status in ("in_progress", "picked_up") and e.pin_attempts >= config.PIN_MAX_ATTEMPTS
    if not (e.status == "picked_up" or recent or locked):
        raise HTTPException(409, "Disputes can be opened while an errand is in progress after pick-up, or within 24 hours of completion.")
    d = Dispute(errand_id=e.id, opened_by=user.id, reason=body.reason.strip())
    if e.status in ("picked_up", "in_progress"):
        e.status = "disputed"
    other = e.runner_id if user.id == e.customer_id else e.customer_id
    notify(db, other, "dispute", "A problem was reported", f"A problem was reported on “{e.title}”. Our team will review it.", "#/errands")
    notify_admins(db, "dispute", "New dispute", f"Errand {e.id}: {body.reason.strip()[:120]}", "#/admin")
    db.add(d)
    db.commit()
    return {"dispute_id": d.id, "message": "We have received your dispute and will respond within 24 hours."}


@router.post("/{errand_id}/rating", status_code=201)
def rate(errand_id: int, body: RatingIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    e = _errand(db, errand_id)
    _own(e, user)
    if e.status != "completed":
        raise HTTPException(409, "You can rate once the errand is completed.")
    ratee = e.runner_id if user.id == e.customer_id else e.customer_id
    if db.scalar(select(Rating).where(Rating.errand_id == e.id, Rating.rater_id == user.id)):
        raise HTTPException(409, "You have already rated this errand.")
    db.add(Rating(errand_id=e.id, rater_id=user.id, ratee_id=ratee, stars=body.stars,
                  comment=(body.comment or "").strip() or None))
    db.commit()
    return {"message": "Thank you. Your rating has been saved."}
