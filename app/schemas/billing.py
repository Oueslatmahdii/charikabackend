"""Billing schemas (Phase 13)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.plans import PlanId


class PlanRead(BaseModel):
    id: PlanId
    name: str
    price_cents: int
    currency: str
    members: int | None  # None = unlimited
    documents: int | None
    storage_mb: int | None
    questions_per_month: int | None
    features: list[str]


class UsageRead(BaseModel):
    members: int  # members + pending invitations
    documents: int
    storage_bytes: int
    questions_this_month: int


class InvoiceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    plan: str
    amount_cents: int
    currency: str
    status: str
    period_start: datetime | None
    period_end: datetime | None
    created_at: datetime


class SubscriptionRead(BaseModel):
    plan: PlanRead
    status: str  # active | past_due
    current_period_start: datetime | None
    current_period_end: datetime | None
    cancel_at_period_end: bool
    grace_until: datetime | None
    provider: str | None


class BillingOverview(BaseModel):
    subscription: SubscriptionRead
    usage: UsageRead
    plans: list[PlanRead]
    invoices: list[InvoiceRead]
    can_manage: bool  # owner only


class CheckoutRequest(BaseModel):
    plan: PlanId


class CheckoutResponse(BaseModel):
    checkout_url: str


class CheckoutSessionRead(BaseModel):
    organization_id: uuid.UUID
    organization_name: str
    plan: PlanRead


class DevCheckoutComplete(BaseModel):
    session: str = Field(min_length=10, max_length=2000)
    outcome: Literal["paid", "failed"]


class WebhookAck(BaseModel):
    result: str  # applied | duplicate
