import html

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from .. import config, pricing
from ..db import SessionLocal
from ..models import Depot, StorageUnit
from ..schemas import QuoteIn, StorageQuoteIn

router = APIRouter(prefix="/api", tags=["public"])
LEGAL_DIR = config.BASE_DIR / "app" / "legal"
LEGAL_REVIEWED = False  # flip to True only after a lawyer has signed off on the texts


@router.get("/health")
def health():
    return {"status": "ok", "business_details_complete": config.business_complete(), "legal_reviewed": LEGAL_REVIEWED}


@router.get("/business")
def business():
    return config.load_business()


@router.get("/tariff")
def tariff():
    return {
        "zones": pricing.ZONES,
        "errand": {
            "price_floor_kes": config.PRICE_FLOOR_KES,
            "max_weight_kg": config.MAX_ERRAND_WEIGHT_KG,
            "customer_additional_fees_kes": 0,
            "commission_percent_deducted_from_runner": round(config.COMMISSION_RATE * 100),
        },
        "storage": pricing.STORAGE_TARIFF,
        "storage_declared_value_cap_kes": config.DECLARED_VALUE_CAP_KES,
        "storage_reservation_hold_hours": 2,
        "storage_overstay": "Each started 24 hours after the paid period is charged at the daily rate for the unit size.",
    }


@router.post("/errands/quote")
def errand_quote(body: QuoteIn):
    return pricing.suggest_price(body.pickup_zone, body.dropoff_zone, body.weight_kg)


@router.post("/storage/quote")
def storage_quote(body: StorageQuoteIn):
    return pricing.storage_fee(body.size, body.hours)


@router.get("/legal/{doc}")
def legal(doc: str):
    if doc not in config.DOC_VERSIONS:
        raise HTTPException(404, "Document not found.")
    text = (LEGAL_DIR / f"{doc}.html").read_text(encoding="utf-8")
    values = {**{k: html.escape(str(v)) for k, v in config.load_business().items()},
              "version": config.DOC_VERSIONS[doc], "cap": f"{config.DECLARED_VALUE_CAP_KES:,}",
              "commission": str(round(config.COMMISSION_RATE * 100)), "max_kg": str(config.MAX_ERRAND_WEIGHT_KG),
              "photo_days": str(config.PHOTO_RETENTION_DAYS), "chat_days": str(config.CHAT_RETENTION_DAYS),
              "notification_days": str(config.NOTIFICATION_RETENTION_DAYS), "pin_attempts": str(config.PIN_MAX_ATTEMPTS)}
    for k, v in values.items():
        text = text.replace("{{" + k + "}}", v)
    return {"doc": doc, "version": config.DOC_VERSIONS[doc], "html": text,
            "draft": (not LEGAL_REVIEWED) or (not config.business_complete())}


@router.get("/depots")
def depots():
    from .storage import availability  # local import avoids a cycle
    with SessionLocal() as db:
        out = []
        for d in db.scalars(select(Depot)).all():
            out.append({"id": d.id, "name": d.name, "zone": d.zone, "address": d.address_text,
                        "opening_hours": d.opening_hours, "available": availability(db, d.id)})
        return out
