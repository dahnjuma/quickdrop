"""Safaricom callback endpoints and payment status.

Daraja does not sign callbacks, so the callback URLs contain a long random secret (MPESA_CALLBACK_SECRET).
Also restrict these paths to Safaricom's published IP ranges at your proxy or firewall.
Every handler returns 200 quickly and settles idempotently. Safaricom masks the customer's phone number in
STK callbacks, so payments are matched only by CheckoutRequestID, never by phone."""
import hmac
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import config, payment_service
from ..db import get_db
from ..deps import current_user
from ..models import Payment, User
from ..payments import Outcome

router = APIRouter(prefix="/api", tags=["payments"])
log = logging.getLogger("quickdrop.mpesa")
ACK = {"ResultCode": 0, "ResultDesc": "Accepted"}


def _check(secret: str) -> None:
    if not config.MPESA_CALLBACK_SECRET or not hmac.compare_digest(secret, config.MPESA_CALLBACK_SECRET):
        raise HTTPException(404, "Not found")


async def _json(request: Request) -> dict:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


@router.post("/mpesa/stk/{secret}")
async def stk_callback(secret: str, request: Request, db: Session = Depends(get_db)):
    _check(secret)
    cb = (await _json(request)).get("Body", {}).get("stkCallback", {})
    checkout_id = cb.get("CheckoutRequestID")
    p = db.scalar(select(Payment).where(Payment.direction == "in", Payment.provider_ref == checkout_id)) if checkout_id else None
    if not p:
        log.warning("STK callback for an unknown payment")
        return ACK
    meta = {i.get("Name"): i.get("Value") for i in (cb.get("CallbackMetadata") or {}).get("Item", []) if isinstance(i, dict)}
    code = str(cb.get("ResultCode"))
    if code == "0":
        if meta.get("Amount") is not None and int(float(meta["Amount"])) != p.amount:
            log.error("STK amount mismatch on payment %s", p.id)
            payment_service.settle_charge(db, p, Outcome(False, None, "amount_mismatch", "Amount did not match"))
        else:
            payment_service.settle_charge(db, p, Outcome(True, str(meta.get("MpesaReceiptNumber") or "")[:40] or None, "0", "Success"))
    else:
        payment_service.settle_charge(db, p, Outcome(False, None, code, str(cb.get("ResultDesc", ""))[:200]))
    return ACK


@router.post("/mpesa/b2c/result/{secret}")
async def b2c_result(secret: str, request: Request, db: Session = Depends(get_db)):
    _check(secret)
    res = (await _json(request)).get("Result", {})
    ids = [i for i in (res.get("OriginatorConversationID"), res.get("ConversationID")) if i]
    p = db.scalar(select(Payment).where(Payment.direction == "out", or_(Payment.provider_ref.in_(ids), Payment.provider_ref2.in_(ids)))) if ids else None
    if not p:
        log.warning("B2C result for an unknown payment")
        return ACK
    if str(res.get("ResultCode")) == "0":
        payment_service.settle_payout(db, p, Outcome(True, str(res.get("TransactionID") or "")[:40] or None, "0", "Success"))
    else:
        payment_service.settle_payout(db, p, Outcome(False, None, str(res.get("ResultCode")), str(res.get("ResultDesc", ""))[:200]))
    return ACK


@router.post("/mpesa/b2c/timeout/{secret}")
async def b2c_timeout(secret: str, request: Request):
    _check(secret)
    log.warning("B2C queue timeout reported by Safaricom; the result may still arrive")
    return ACK


@router.get("/payments/{payment_id}")
def payment_status(payment_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = db.get(Payment, payment_id)
    if not p or p.user_id != user.id or p.direction != "in":
        raise HTTPException(404, "Payment not found.")
    payment_service.refresh(db, p)
    return payment_service.public(p)
