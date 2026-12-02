from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import payment_service
from ..db import get_db
from ..deps import require_role
from ..models import Dispute, Errand, Payment, User, utcnow
from ..notify import notify
from ..schemas import ResolveIn, StaffIn, VerifyIn
from ..security import hash_password
import secrets

router = APIRouter(prefix="/api/admin", tags=["admin"])
admin_only = require_role("admin")


@router.get("/runners/pending")
def pending_runners(_: User = Depends(admin_only), db: Session = Depends(get_db)):
    rows = db.scalars(select(User).where(User.role == "runner", User.runner_verified == False,  # noqa: E712
                                         User.deleted_at.is_(None))).all()
    return [{"id": u.id, "name": u.full_name, "phone": u.phone, "registered": u.created_at.isoformat() + "Z"} for u in rows]


@router.post("/runners/{user_id}/verify")
def verify_runner(user_id: int, body: VerifyIn, _: User = Depends(admin_only), db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u or u.role != "runner" or u.deleted_at:
        raise HTTPException(404, "Runner not found.")
    u.runner_verified, u.verification_ref = True, body.verification_ref  # reference only, never ID numbers
    notify(db, u.id, "verified", "You are approved", "Your runner account is approved. You can now bid on errands.", "#/errands", text_message=True)
    db.commit()
    return {"id": u.id, "runner_verified": True}


@router.post("/staff", status_code=201)
def create_staff(body: StaffIn, _: User = Depends(admin_only), db: Session = Depends(get_db)):
    if db.scalar(select(User).where(User.phone == body.phone)):
        raise HTTPException(409, "That phone number is already registered.")
    u = User(full_name=body.full_name.strip(), phone=body.phone, password_hash=hash_password(body.password),
             role=body.role, unsubscribe_token=secrets.token_urlsafe(32))
    db.add(u)
    db.commit()
    return {"id": u.id, "role": u.role}


@router.get("/disputes")
def disputes(_: User = Depends(admin_only), db: Session = Depends(get_db)):
    return [{"id": d.id, "errand_id": d.errand_id, "reason": d.reason, "created_at": d.created_at.isoformat() + "Z"}
            for d in db.scalars(select(Dispute).where(Dispute.status == "open"))]


@router.post("/disputes/{dispute_id}/resolve")
def resolve(dispute_id: int, body: ResolveIn, _: User = Depends(admin_only), db: Session = Depends(get_db)):
    d = db.get(Dispute, dispute_id)
    if not d or d.status != "open":
        raise HTTPException(404, "Open dispute not found.")
    e = db.get(Errand, d.errand_id)
    held = e.status == "disputed"  # money still held in escrow
    if body.outcome == "refund":
        payment_service.send_payout(db, "dispute_refund", e.id, e.customer_id, e.agreed_price, "QuickDrop refund")
        if held:
            e.status = "cancelled"
    elif held:
        payment_service.send_payout(db, "dispute_payout", e.id, e.runner_id, e.runner_payout, "QuickDrop errand")
        from ..models import LedgerEntry
        db.add(LedgerEntry(kind="errand_commission", ref_type="errand", ref_id=e.id, amount=e.commission))
        e.status, e.completed_at = "completed", utcnow()
    d.status, d.resolved_at = ("refunded" if body.outcome == "refund" else "released"), utcnow()
    for uid in (e.customer_id, e.runner_id):
        notify(db, uid, "dispute_resolved", "Problem resolved", f"Our team has decided the problem reported on “{e.title}”.", "#/errands")
    db.commit()
    return {"dispute_id": d.id, "status": d.status}


@router.get("/payments/attention")
def payments_needing_attention(_: User = Depends(admin_only), db: Session = Depends(get_db)):
    """Payouts or refunds that failed, or have been pending for over 30 minutes.
    Only failed ones can be retried: check the M-Pesa statement before acting on a stuck pending one, to avoid paying twice."""
    from datetime import timedelta
    stale = utcnow() - timedelta(minutes=30)
    rows = db.scalars(select(Payment).where(Payment.direction == "out", Payment.handled.is_(False),
                                            (Payment.status == "failed") | ((Payment.status == "pending") & (Payment.created_at < stale)))).all()
    return [{"payment_id": p.id, "purpose": p.purpose, "ref_id": p.ref_id, "amount": p.amount, "status": p.status,
             "reason": p.result_desc, "created_at": p.created_at.isoformat() + "Z"} for p in rows]


@router.post("/payments/{payment_id}/retry")
def retry(payment_id: int, _: User = Depends(admin_only), db: Session = Depends(get_db)):
    p = db.get(Payment, payment_id)
    if not p or p.direction != "out" or p.status != "failed" or p.handled:
        raise HTTPException(404, "No retryable payout found.")
    new = payment_service.retry_payout(db, p)
    return {"payment_id": new.id, "status": new.status}
