"""Money movements and what they trigger.

A customer payment is only 'done' when Safaricom says so (callback, or a status query if the callback is lost).
Only then does the errand become 'paid' or the storage unit 'reserved'. Settling is idempotent, because
Safaricom can send the same callback more than once.

If money arrives for something that can no longer be fulfilled (the customer cancelled while the prompt was open,
the hold expired), it is refunded automatically."""
import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config, payments, pricing
from .models import Errand, LedgerEntry, Payment, StorageBooking, User, utcnow
from .notify import notify, notify_admins
from .payments import Outcome
from .security import new_salt

log = logging.getLogger("quickdrop.payments")

LEDGER_IN = {"errand": "errand_payment_in", "storage": "storage_payment_in", "overstay": "storage_payment_in"}
LEDGER_OUT = {"errand_payout": "errand_payout", "dispute_payout": "errand_payout", "errand_refund": "errand_refund",
              "dispute_refund": "errand_refund", "storage_refund": "storage_refund"}
REF_TYPE = {"errand": "errand", "errand_payout": "errand", "dispute_payout": "errand", "errand_refund": "errand",
            "dispute_refund": "errand", "storage": "storage", "overstay": "storage", "storage_refund": "storage"}


def public(p: Payment) -> dict:
    out = {"payment_id": p.id, "status": p.status, "amount": p.amount, "receipt": p.receipt}
    if p.status == "pending":
        out["message"] = f"Check your phone and enter your M-Pesa PIN to approve KES {p.amount:,}."
    elif p.status == "failed":
        out["message"] = payments.friendly(p.result_code)
    elif p.status == "expired":
        out["message"] = "The payment request expired. You have not been charged. Please try again."
    return out


def pending_charge(db: Session, purpose: str, ref_id: int) -> Payment | None:
    cutoff = utcnow() - timedelta(minutes=config.PENDING_PAYMENT_MINUTES)
    return db.scalar(select(Payment).where(Payment.direction == "in", Payment.purpose == purpose, Payment.ref_id == ref_id,
                                           Payment.status == "pending", Payment.created_at > cutoff))


# ---------------------------------------------------------------- collecting money
def start_charge(db: Session, user: User, purpose: str, ref_id: int, amount: int) -> Payment:
    p = Payment(direction="in", purpose=purpose, ref_id=ref_id, user_id=user.id, amount=amount)
    db.add(p)
    db.flush()
    init = payments.provider.initiate_charge(user.phone, amount, f"QD{purpose[0].upper()}{ref_id}", "QuickDrop")
    if not init.ok:
        p.status, p.result_desc = "failed", init.message[:200]
        db.commit()
        return p
    p.provider_ref, p.provider_ref2 = init.ref, init.ref2
    db.commit()
    if payments.provider.synchronous:
        settle_charge(db, p, payments.provider.charge_outcome(user.phone, amount))
    return p


def settle_charge(db: Session, p: Payment, outcome: Outcome) -> Payment:
    if p.status not in ("pending", "expired"):  # already settled: repeated callbacks do nothing
        return p
    p.status = "succeeded" if outcome.success else "failed"
    p.receipt, p.result_code, p.result_desc = outcome.receipt, outcome.code or None, (outcome.desc or "")[:200] or None
    p.completed_at = utcnow()
    if outcome.success:
        db.add(LedgerEntry(kind=LEDGER_IN[p.purpose], ref_type=REF_TYPE[p.purpose], ref_id=p.ref_id, amount=p.amount,
                           user_id=p.user_id, provider_receipt=outcome.receipt))
        EFFECTS[p.purpose](db, p)
    else:
        link = "#/errands" if p.purpose == "errand" else "#/storage"
        notify(db, p.user_id, "payment_failed", "Payment not completed", payments.friendly(p.result_code), link)
    db.commit()
    return p


def _refund_late_money(db: Session, p: Payment, why: str) -> None:
    kind = "storage_refund" if p.purpose in ("storage", "overstay") else "errand_refund"
    send_payout(db, kind, p.ref_id, p.user_id, p.amount, why)
    notify(db, p.user_id, "refund", "Refund on its way", f"{why} Your KES {p.amount:,} is being refunded.", "#/account")


def _effect_errand(db: Session, p: Payment) -> None:
    e = db.get(Errand, p.ref_id)
    if not e or e.status != "awaiting_payment":
        return _refund_late_money(db, p, "This errand was no longer waiting for payment.")
    e.status, e.pin_salt = "in_progress", new_salt()
    notify(db, e.customer_id, "paid", "Payment received", f"Your payment for “{e.title}” is held until delivery. Your delivery PIN is in the errand.", "#/errands", text_message=True)
    notify(db, e.runner_id, "paid", "Errand paid: go ahead", f"The customer has paid for “{e.title}”. You can collect the item now.", "#/errands", text_message=True)


def _effect_storage(db: Session, p: Payment) -> None:
    b = db.get(StorageBooking, p.ref_id)
    now = utcnow()
    clash = b and db.scalar(select(StorageBooking.id).where(
        StorageBooking.unit_id == b.unit_id, StorageBooking.id != b.id,
        (StorageBooking.status == "checked_in") | (StorageBooking.status.in_(("pending_payment", "confirmed")) & (StorageBooking.ends_at > now))))
    if not b or b.status != "pending_payment" or clash:
        return _refund_late_money(db, p, "This unit was no longer being held for you.")
    b.status, b.pin_salt, b.ends_at = "confirmed", new_salt(), now + timedelta(hours=2)
    notify(db, b.customer_id, "storage_paid", "Storage reserved", "Your unit is reserved for 2 hours. Your booking code and PIN are in the app.", "#/storage", text_message=True)


def _effect_overstay(db: Session, p: Payment) -> None:
    b = db.get(StorageBooking, p.ref_id)
    if not b or b.status != "checked_in":
        return _refund_late_money(db, p, "Nothing was due on this booking any more.")
    days = max(1, p.amount // pricing.STORAGE_TARIFF[b.size]["per_day"])
    b.ends_at = b.ends_at + timedelta(days=days)
    notify(db, b.customer_id, "overstay_paid", "Extra time paid", f"Your stored goods are covered for {days} more day(s).", "#/storage")


EFFECTS = {"errand": _effect_errand, "storage": _effect_storage, "overstay": _effect_overstay}


# ---------------------------------------------------------------- paying out / refunding
def send_payout(db: Session, purpose: str, ref_id: int, user_id: int | None, amount: int, remarks: str = "QuickDrop") -> Payment:
    p = Payment(direction="out", purpose=purpose, ref_id=ref_id, user_id=user_id, amount=amount)
    db.add(p)
    db.flush()
    user = db.get(User, user_id) if user_id else None
    if not user or not user.phone:
        p.status, p.result_desc = "failed", "No phone number on file"
    else:
        init = payments.provider.initiate_payout(user.phone, amount, f"QD{ref_id}", remarks)
        if not init.ok:
            p.status, p.result_desc = "failed", init.message[:200]
        else:
            p.provider_ref, p.provider_ref2 = init.ref, init.ref2
            db.commit()
            if payments.provider.synchronous:
                return settle_payout(db, p, payments.provider.payout_outcome(user.phone, amount))
            return p
    notify_admins(db, "payout_failed", "A payout needs attention", f"A KES {amount:,} payment could not be sent.", "#/admin")
    db.commit()
    return p


def settle_payout(db: Session, p: Payment, outcome: Outcome) -> Payment:
    if p.status not in ("pending", "failed") or (p.status == "failed" and p.handled):
        return p
    p.status = "succeeded" if outcome.success else "failed"
    p.receipt, p.result_code, p.result_desc = outcome.receipt, outcome.code or None, (outcome.desc or "")[:200] or None
    p.completed_at = utcnow()
    if outcome.success:
        db.add(LedgerEntry(kind=LEDGER_OUT[p.purpose], ref_type=REF_TYPE[p.purpose], ref_id=p.ref_id, amount=p.amount,
                           user_id=p.user_id, provider_receipt=outcome.receipt))
        refund = "refund" in p.purpose
        notify(db, p.user_id, "refund_sent" if refund else "payout_sent", "Refund sent" if refund else "Payout sent",
               f"KES {p.amount:,} has been sent to your M-Pesa.", "#/account", text_message=True)
    else:
        notify_admins(db, "payout_failed", "A payout needs attention", f"A KES {p.amount:,} payment failed: {p.result_desc or 'unknown reason'}.", "#/admin")
    db.commit()
    return p


def retry_payout(db: Session, p: Payment) -> Payment:
    p.handled = True
    db.commit()
    return send_payout(db, p.purpose, p.ref_id, p.user_id, p.amount)


# ---------------------------------------------------------------- reconciliation
def refresh(db: Session, p: Payment) -> Payment:
    """Called when someone looks at a payment: asks Safaricom if the callback is late, and expires stale prompts."""
    if p.status != "pending" or p.direction != "in":
        return p
    age = (utcnow() - p.created_at).total_seconds()
    if age >= 15 and not payments.provider.synchronous and p.provider_ref:
        outcome = payments.provider.query_charge(p.provider_ref)
        if outcome:
            return settle_charge(db, p, outcome)
    if age > config.PENDING_PAYMENT_MINUTES * 60:
        p.status, p.result_desc = "expired", "No response from M-Pesa"
        db.commit()
    return p
