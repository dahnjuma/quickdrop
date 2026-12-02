"""Database models.

Data-minimisation notes: we deliberately do NOT store date of birth, national ID numbers,
IP addresses, device identifiers or GPS traces. Identity checks for runners are done by a
verification provider (or staff) and we keep only the yes/no outcome and a reference.
"""
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(20), unique=True, nullable=True)  # needed for M-Pesa
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)               # optional
    password_hash: Mapped[str | None] = mapped_column(String(300), nullable=True)
    role: Mapped[str] = mapped_column(String(12), default="customer")  # customer|runner|attendant|admin
    runner_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verification_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    marketing_email_opt_in: Mapped[bool] = mapped_column(Boolean, default=False)
    unsubscribe_token: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def display_name(self) -> str:
        """Other users only ever see first name + initial."""
        if self.deleted_at:
            return "Deleted user"
        parts = self.full_name.split()
        return parts[0] if len(parts) == 1 else f"{parts[0]} {parts[-1][0]}."


class ConsentRecord(Base):
    __tablename__ = "consent_records"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    purpose: Mapped[str] = mapped_column(String(30))  # terms|privacy|adult_18_plus|marketing_email
    document_version: Mapped[str] = mapped_column(String(40))
    granted: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Errand(Base):
    __tablename__ = "errands"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    runner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    pickup_text: Mapped[str] = mapped_column(String(200))
    dropoff_text: Mapped[str] = mapped_column(String(200))
    pickup_zone: Mapped[str] = mapped_column(String(1))
    dropoff_zone: Mapped[str] = mapped_column(String(1))
    weight_kg: Mapped[float] = mapped_column(default=1.0)
    offered_price: Mapped[int] = mapped_column(Integer)
    agreed_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    commission: Mapped[int | None] = mapped_column(Integer, nullable=True)
    runner_payout: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # open -> awaiting_payment -> in_progress -> picked_up -> completed | cancelled | disputed
    status: Mapped[str] = mapped_column(String(20), default="open")
    pin_salt: Mapped[str | None] = mapped_column(String(32), nullable=True)  # the PIN is derived from this + a server secret
    pin_attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    customer: Mapped[User] = relationship(foreign_keys=[customer_id])
    runner: Mapped[User | None] = relationship(foreign_keys=[runner_id])
    bids: Mapped[list["Bid"]] = relationship(back_populates="errand")


class Bid(Base):
    __tablename__ = "bids"
    __table_args__ = (UniqueConstraint("errand_id", "runner_id", name="one_bid_per_runner"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    errand_id: Mapped[int] = mapped_column(ForeignKey("errands.id"))
    runner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    price: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending|accepted|rejected
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    errand: Mapped[Errand] = relationship(back_populates="bids")
    runner: Mapped[User] = relationship()


class Rating(Base):
    """Ratings can only come from the two people on a completed errand, once each.
    There is no admin 'create rating' path, so reviews cannot be fabricated."""
    __tablename__ = "ratings"
    __table_args__ = (UniqueConstraint("errand_id", "rater_id", name="one_rating_per_party"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    errand_id: Mapped[int] = mapped_column(ForeignKey("errands.id"))
    rater_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    ratee_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    stars: Mapped[int] = mapped_column(Integer)
    comment: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Dispute(Base):
    __tablename__ = "disputes"
    id: Mapped[int] = mapped_column(primary_key=True)
    errand_id: Mapped[int] = mapped_column(ForeignKey("errands.id"))
    opened_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    reason: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(12), default="open")  # open|refunded|released
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Depot(Base):
    __tablename__ = "depots"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    zone: Mapped[str] = mapped_column(String(1))
    address_text: Mapped[str] = mapped_column(String(200))
    opening_hours: Mapped[str] = mapped_column(String(60), default="06:00-21:00")
    units: Mapped[list["StorageUnit"]] = relationship(back_populates="depot")


class StorageUnit(Base):
    __tablename__ = "storage_units"
    id: Mapped[int] = mapped_column(primary_key=True)
    depot_id: Mapped[int] = mapped_column(ForeignKey("depots.id"))
    size: Mapped[str] = mapped_column(String(10))  # small|medium|large
    label: Mapped[str] = mapped_column(String(20))
    depot: Mapped[Depot] = relationship(back_populates="units")


class StorageBooking(Base):
    __tablename__ = "storage_bookings"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    unit_id: Mapped[int] = mapped_column(ForeignKey("storage_units.id"))
    booking_code: Mapped[str] = mapped_column(String(12), unique=True)
    pin_salt: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pin_attempts: Mapped[int] = mapped_column(Integer, default=0)
    reminder_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    size: Mapped[str] = mapped_column(String(10))
    hours: Mapped[int] = mapped_column(Integer)
    fee: Mapped[int] = mapped_column(Integer)
    declared_value: Mapped[int] = mapped_column(Integer, default=0)
    items_description: Mapped[str] = mapped_column(String(300), default="")
    # pending_payment -> confirmed -> checked_in -> collected | cancelled | expired
    status: Mapped[str] = mapped_column(String(20), default="pending_payment")
    starts_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ends_at: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    unit: Mapped[StorageUnit] = relationship()


class LedgerEntry(Base):
    """Financial record. Kept (without personal details) after account deletion
    because accounting records must be retained."""
    __tablename__ = "ledger"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))  # errand_payment_in|errand_payout|errand_commission|errand_refund|storage_payment_in|storage_refund
    ref_type: Mapped[str] = mapped_column(String(12))
    ref_id: Mapped[int] = mapped_column(Integer)
    amount: Mapped[int] = mapped_column(Integer)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    provider_receipt: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class DeletionRequest(Base):
    """Audit record of an erasure request. Holds no personal data on purpose."""
    __tablename__ = "deletion_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="completed")


class Payment(Base):
    """One M-Pesa money movement. direction 'in' = customer pays us (STK push);
    'out' = we pay someone (B2C payout or refund). Results arrive asynchronously from Safaricom.
    No phone number is stored here: it is read from the user record only at the moment of the request."""
    __tablename__ = "payments"
    id: Mapped[int] = mapped_column(primary_key=True)
    direction: Mapped[str] = mapped_column(String(3))
    purpose: Mapped[str] = mapped_column(String(20))  # errand|storage|overstay|errand_payout|errand_refund|storage_refund|dispute_refund|dispute_payout
    ref_id: Mapped[int] = mapped_column(Integer)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    amount: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(10), default="pending")  # pending|succeeded|failed|expired
    provider_ref: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)   # CheckoutRequestID / OriginatorConversationID
    provider_ref2: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)  # MerchantRequestID / ConversationID
    receipt: Mapped[str | None] = mapped_column(String(40), nullable=True)
    result_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    result_desc: Mapped[str | None] = mapped_column(String(200), nullable=True)
    handled: Mapped[bool] = mapped_column(Boolean, default=False)  # a failed payout that staff have retried or closed
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(String(300))
    link: Mapped[str | None] = mapped_column(String(60), nullable=True)
    read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Message(Base):
    """Chat between the customer and the runner of one errand (keeps phone numbers private)."""
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    errand_id: Mapped[int] = mapped_column(ForeignKey("errands.id"), index=True)
    sender_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    body: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ProofPhoto(Base):
    """Pick-up / delivery photo. The file is re-encoded on upload, so location and camera metadata are removed."""
    __tablename__ = "proof_photos"
    id: Mapped[int] = mapped_column(primary_key=True)
    errand_id: Mapped[int] = mapped_column(ForeignKey("errands.id"), index=True)
    uploader_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    kind: Mapped[str] = mapped_column(String(10))  # pickup|delivery
    filename: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
