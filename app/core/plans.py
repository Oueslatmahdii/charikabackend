"""Subscription plans (Phase 13). Prices are PLACEHOLDERS — a business decision.

`None` = unlimited. Limits are checked on the server when something is ADDED
(upload, invitation, question); going down a plan never deletes data — it only
blocks new additions until usage is back under the limit.
"""

from dataclasses import dataclass
from enum import StrEnum


class PlanId(StrEnum):
    FREE = "free"
    PRO = "pro"
    BUSINESS = "business"


@dataclass(frozen=True)
class Plan:
    id: PlanId
    name: str
    price_cents: int  # per month, in settings.billing_currency
    members: int | None
    documents: int | None
    storage_mb: int | None
    questions_per_month: int | None
    features: tuple[str, ...]


PLANS: dict[PlanId, Plan] = {
    PlanId.FREE: Plan(
        PlanId.FREE, "Free", 0, members=5, documents=25, storage_mb=100, questions_per_month=100,
        features=("5 members", "25 documents", "100 AI questions / month"),
    ),
    PlanId.PRO: Plan(
        PlanId.PRO, "Pro", 2900, members=20, documents=1000, storage_mb=5_000, questions_per_month=3_000,
        features=("20 members", "1,000 documents", "3,000 AI questions / month", "OCR for scanned PDFs"),
    ),
    PlanId.BUSINESS: Plan(
        PlanId.BUSINESS, "Business", 9900, members=None, documents=None, storage_mb=50_000, questions_per_month=20_000,
        features=("Unlimited members", "Unlimited documents", "20,000 AI questions / month", "Priority support"),
    ),
}

PAID_PLANS = (PlanId.PRO, PlanId.BUSINESS)
