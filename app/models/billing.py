"""Billing (Phase 13): one subscription per organization, invoices, usage, webhook log."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin, utcnow
from app.db.tenancy import TenantMixin


class SubscriptionStatus(StrEnum):
    ACTIVE = "active"
    PAST_DUE = "past_due"  # last payment failed: grace period before downgrade


class Subscription(UUIDPrimaryKeyMixin, TimestampMixin, TenantMixin, Base):
    """The organization's plan. Created lazily (Free) the first time it is needed."""

    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("organization_id", name="uq_subscriptions_organization"),
        CheckConstraint("plan IN ('free', 'pro', 'business')", name="plan_valid"),
        CheckConstraint("status IN ('active', 'past_due')", name="status_valid"),
    )

    plan: Mapped[str] = mapped_column(String(20), default="free", server_default="free")
    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active")
    current_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Cancelled by the owner: stays on the paid plan until the period ends.
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Past due: downgraded to Free if still unpaid after this date.
    grace_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider: Mapped[str | None] = mapped_column(String(30))
    provider_subscription_id: Mapped[str | None] = mapped_column(String(200))


class InvoiceStatus(StrEnum):
    PAID = "paid"
    FAILED = "failed"


class Invoice(UUIDPrimaryKeyMixin, TenantMixin, Base):
    __tablename__ = "invoices"
    __table_args__ = (
        CheckConstraint("status IN ('paid', 'failed')", name="status_valid"),
        CheckConstraint("amount_cents >= 0", name="amount_non_negative"),
        Index("ix_invoices_organization_created", "organization_id", "created_at"),
    )

    plan: Mapped[str] = mapped_column(String(20))
    amount_cents: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(20))
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_payment_id: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())


class BillingEvent(UUIDPrimaryKeyMixin, Base):
    """Webhook events already processed: providers retry deliveries, so the same
    event can arrive twice — the unique id makes processing idempotent."""

    __tablename__ = "billing_events"

    event_id: Mapped[str] = mapped_column(String(200), unique=True)
    type: Mapped[str] = mapped_column(String(50))
    organization_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("organizations.id", ondelete="SET NULL"))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())


class UsageEvent(UUIDPrimaryKeyMixin, TenantMixin, Base):
    """Metered usage (AI questions), counted per calendar month (UTC)."""

    __tablename__ = "usage_events"
    __table_args__ = (Index("ix_usage_events_org_kind_created", "organization_id", "kind", "created_at"),)

    kind: Mapped[str] = mapped_column(String(30))  # "question"
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
