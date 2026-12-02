"""Pricing rules: errand price guidance, fee breakdown and storage tariff.

Everything a customer or runner pays or earns is computed here, in one place, so the UI,
the API and the receipts can never disagree (no hidden fees)."""
import math

from . import config

# Indicative pilot zones (to be confirmed with footfall data in Phase 0).
ZONES = {
    "A": "Railways, bus stations and River Road side",
    "B": "Kencom, Tom Mboya Street and Moi Avenue",
    "C": "Kimathi, Koinange and Biashara Street",
}

STORAGE_TARIFF = {  # KES: per 4 hours, per day, per week
    "small": {"per_4h": 100, "per_day": 200, "per_week": 1000, "suits": "Handbag, laptop bag, shopping bags"},
    "medium": {"per_4h": 150, "per_day": 300, "per_week": 1500, "suits": "Suitcase, large carton"},
    "large": {"per_4h": 300, "per_day": 600, "per_week": 3000, "suits": "Several cartons, trader stock"},
}


def suggest_price(pickup_zone: str, dropoff_zone: str, weight_kg: float) -> dict:
    base = 150 if pickup_zone == dropoff_zone else 250
    extra = max(0.0, weight_kg - 2) * 20
    suggested = int(round((base + extra) / 10.0) * 10)
    return {
        "floor": config.PRICE_FLOOR_KES,
        "suggested": suggested,
        "band_low": max(config.PRICE_FLOOR_KES, int(round(suggested * 0.8 / 10.0) * 10)),
        "band_high": int(round(suggested * 1.5 / 10.0) * 10),
    }


def fee_breakdown(price: int) -> dict:
    """The customer pays exactly the agreed price. The platform commission is taken out of
    the runner's side and shown to both parties."""
    commission = int(math.floor(price * config.COMMISSION_RATE + 0.5))
    return {
        "agreed_price": price,
        "customer_pays": price,
        "additional_customer_fees": 0,
        "commission_rate_percent": round(config.COMMISSION_RATE * 100),
        "platform_commission": commission,
        "runner_payout": price - commission,
    }


def storage_fee(size: str, hours: int) -> dict:
    t = STORAGE_TARIFF[size]
    weeks, rem = divmod(hours, 168)
    days, rem = divmod(rem, 24)
    blocks = math.ceil(rem / 4)
    tail = min(days * t["per_day"] + blocks * t["per_4h"], (days + 1) * t["per_day"])
    total = min(weeks * t["per_week"] + tail, (weeks + 1) * t["per_week"])
    return {"size": size, "hours": hours, "fee": total, "additional_fees": 0}
