import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from . import config

Zone = Literal["A", "B", "C"]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_phone(raw: str) -> str:
    s = re.sub(r"[\s\-()]", "", raw or "")
    s = s[1:] if s.startswith("+") else s
    if s.startswith("0") and len(s) == 10:
        s = "254" + s[1:]
    if not re.fullmatch(r"254[17]\d{8}", s):
        raise ValueError("Enter a valid Kenyan mobile number, for example 0712 345 678.")
    return "+" + s


def _clean_email(v: str | None) -> str | None:
    if v is None or not v.strip():
        return None
    v = v.strip().lower()
    if len(v) > 254 or not EMAIL_RE.match(v):
        raise ValueError("Enter a valid email address or leave this blank.")
    return v


class RegisterIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    phone: str
    password: str = Field(min_length=10, max_length=128)
    role: Literal["customer", "runner"] = "customer"
    email: str | None = None
    # No pre-ticked boxes: every one of these defaults to False and must be set deliberately.
    accept_terms: bool = False
    accept_privacy: bool = False
    confirm_18_plus: bool = False
    marketing_email_opt_in: bool = False

    validate_phone = field_validator("phone")(lambda cls, v: normalize_phone(v))
    validate_email = field_validator("email")(lambda cls, v: _clean_email(v))

    @model_validator(mode="after")
    def need_email_for_marketing(self):
        if self.marketing_email_opt_in and not self.email:
            raise ValueError("Add an email address if you want to receive offers by email.")
        return self


class LoginIn(BaseModel):
    phone: str
    password: str

    validate_phone = field_validator("phone")(lambda cls, v: normalize_phone(v))


class ProfileIn(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    email: str | None = None
    clear_email: bool = False

    validate_email = field_validator("email")(lambda cls, v: _clean_email(v))


class ConsentIn(BaseModel):
    marketing_email_opt_in: bool


class DeleteIn(BaseModel):
    password: str


class QuoteIn(BaseModel):
    pickup_zone: Zone
    dropoff_zone: Zone
    weight_kg: float = Field(gt=0, le=config.MAX_ERRAND_WEIGHT_KG)


class ErrandIn(QuoteIn):
    title: str = Field(min_length=3, max_length=120)
    description: str = Field(default="", max_length=500)
    pickup_text: str = Field(min_length=3, max_length=200)
    dropoff_text: str = Field(min_length=3, max_length=200)
    offered_price: int = Field(ge=config.PRICE_FLOOR_KES, le=50000)
    confirm_allowed_items: bool = False


class BidIn(BaseModel):
    price: int = Field(ge=config.PRICE_FLOOR_KES, le=50000)


class AcceptIn(BaseModel):
    bid_id: int


class PinIn(BaseModel):
    pin: str = Field(pattern=r"^\d{6}$")


class RatingIn(BaseModel):
    stars: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=500)


class DisputeIn(BaseModel):
    reason: str = Field(min_length=10, max_length=500)


class StorageQuoteIn(BaseModel):
    size: Literal["small", "medium", "large"]
    hours: int = Field(ge=1, le=config.MAX_STORAGE_HOURS)


class BookingIn(StorageQuoteIn):
    depot_id: int
    declared_value: int = Field(ge=0, le=config.DECLARED_VALUE_CAP_KES)
    items_description: str = Field(default="", max_length=300)
    confirm_allowed_items: bool = False


class CheckInIn(BaseModel):
    booking_code: str = Field(min_length=4, max_length=12)


class ReleaseIn(CheckInIn):
    pin: str = Field(pattern=r"^\d{6}$")


class StaffIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    phone: str
    password: str = Field(min_length=10, max_length=128)
    role: Literal["attendant", "admin"] = "attendant"

    validate_phone = field_validator("phone")(lambda cls, v: normalize_phone(v))


class VerifyIn(BaseModel):
    verification_ref: str = Field(min_length=3, max_length=80)


class ResolveIn(BaseModel):
    outcome: Literal["refund", "release"]
