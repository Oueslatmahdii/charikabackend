"""Billing: plans, usage limits, checkout, webhooks, renewals (Phase 13).

Payment flow (same shape as Stripe/Konnect/Paddle):

    owner ─► POST /billing/checkout {plan} ─► provider checkout URL
          ─► pays on the provider's page
    provider ─► POST /api/v1/billing/webhook (signed) ─► subscription updated, invoice saved

The "dev" provider plays the provider's role locally: its checkout page lives
in our frontend and its webhook events are signed with BILLING_WEBHOOK_SECRET,
so the webhook code path is exactly the one a real provider would hit.

Guarantees:
* webhooks are verified (HMAC-SHA256 + timestamp) and idempotent (event ids);
* limits are enforced on the server when something is ADDED;
* failed payment → past_due, grace period, then automatic downgrade to Free;
* cancellation keeps the paid plan until the end of the paid period.
"""

import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import audit
from app.core.config import settings
from app.core.errors import AppError
from app.core.plans import PAID_PLANS, PLANS, Plan, PlanId
from app.db.mixins import utcnow
from app.models.billing import (
    BillingEvent,
    Invoice,
    InvoiceStatus,
    Subscription,
    SubscriptionStatus,
    UsageEvent,
)
from app.models.document import Document
from app.models.invitation import Invitation, InvitationStatus
from app.models.organization import Membership, Organization

logger = logging.getLogger(__name__)

PERIOD = timedelta(days=30)
WEBHOOK_TOLERANCE_SECONDS = 300


class PlanLimitError(AppError):
    status_code = 402  # Payment Required: upgrading the plan solves it
    code = "plan_limit_reached"
    message = "Your plan's limit is reached. Upgrade the plan to continue."


class BillingError(AppError):
    status_code = 400
    code = "billing_error"
    message = "This billing action isn't possible right now."


class InvalidWebhookError(AppError):
    status_code = 400
    code = "invalid_webhook"
    message = "Invalid webhook signature."


# --- Subscription + usage -------------------------------------------------------------------


async def get_subscription(db: AsyncSession, organization_id: uuid.UUID, *, lock: bool = False) -> Subscription:
    """The organization's subscription; a Free one is created the first time."""
    stmt = select(Subscription).where(Subscription.organization_id == organization_id)
    if lock:
        stmt = stmt.with_for_update()
    subscription = await db.scalar(stmt)
    if subscription is None:
        # ON CONFLICT: two first requests at the same moment must not fail, and
        # must not roll back the session (that would expire everything loaded).
        await db.execute(
            pg_insert(Subscription)
            .values(organization_id=organization_id, plan=PlanId.FREE)
            .on_conflict_do_nothing(index_elements=["organization_id"])
        )
        subscription = await db.scalar(stmt)
    return subscription


def plan_of(subscription: Subscription) -> Plan:
    return PLANS[PlanId(subscription.plan)]


def month_start(now: datetime | None = None) -> datetime:
    now = now or utcnow()
    return datetime(now.year, now.month, 1, tzinfo=UTC)


@dataclass
class Usage:
    members: int
    documents: int
    storage_bytes: int
    questions_this_month: int


async def usage(db: AsyncSession, organization_id: uuid.UUID) -> Usage:
    now = utcnow()
    members = await db.scalar(
        select(func.count()).select_from(Membership).where(Membership.organization_id == organization_id)
    )
    pending = await db.scalar(
        select(func.count()).select_from(Invitation).where(
            Invitation.organization_id == organization_id,
            Invitation.status == InvitationStatus.PENDING,
            Invitation.expires_at > now,
        )
    )
    documents, storage = (
        await db.execute(
            select(func.count(), func.coalesce(func.sum(Document.size_bytes), 0)).where(
                Document.organization_id == organization_id
            )
        )
    ).one()
    questions = await db.scalar(
        select(func.count()).select_from(UsageEvent).where(
            UsageEvent.organization_id == organization_id,
            UsageEvent.kind == "question",
            UsageEvent.created_at >= month_start(now),
        )
    )
    return Usage((members or 0) + (pending or 0), documents, int(storage), questions or 0)


def _limit_error(resource: str, limit: int, used: int, plan: Plan, message: str) -> PlanLimitError:
    return PlanLimitError(
        message, details={"resource": resource, "limit": limit, "used": used, "plan": plan.id}
    )


async def check_can_add_member(db: AsyncSession, organization_id: uuid.UUID) -> None:
    plan = plan_of(await get_subscription(db, organization_id))
    used = (await usage(db, organization_id)).members
    if plan.members is not None and used >= plan.members:
        raise _limit_error("members", plan.members, used, plan,
                           f"The {plan.name} plan allows {plan.members} members (invitations included).")


async def check_can_upload(db: AsyncSession, organization_id: uuid.UUID, size_bytes: int) -> None:
    plan = plan_of(await get_subscription(db, organization_id))
    current = await usage(db, organization_id)
    if plan.documents is not None and current.documents >= plan.documents:
        raise _limit_error("documents", plan.documents, current.documents, plan,
                           f"The {plan.name} plan allows {plan.documents} documents.")
    if plan.storage_mb is not None and current.storage_bytes + size_bytes > plan.storage_mb * 1024 * 1024:
        raise _limit_error("storage", plan.storage_mb, current.storage_bytes // (1024 * 1024), plan,
                           f"The {plan.name} plan includes {plan.storage_mb} MB of storage.")


async def use_question(db: AsyncSession, organization_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Check the monthly question allowance and count this question (commits)."""
    plan = plan_of(await get_subscription(db, organization_id))
    used = (await usage(db, organization_id)).questions_this_month
    if plan.questions_per_month is not None and used >= plan.questions_per_month:
        raise _limit_error("questions", plan.questions_per_month, used, plan,
                           f"The {plan.name} plan includes {plan.questions_per_month} AI questions per month.")
    db.add(UsageEvent(organization_id=organization_id, kind="question", user_id=user_id))
    await db.commit()


# --- Dev payment provider: checkout sessions ---------------------------------------------------


def _sign(payload: bytes) -> str:
    return hmac.new(settings.billing_webhook_secret.get_secret_value().encode(), payload, hashlib.sha256).hexdigest()


def create_checkout_session(organization_id: uuid.UUID, plan: PlanId) -> str:
    """A signed, short-lived description of what is being bought (dev provider)."""
    body = json.dumps(
        {"org": str(organization_id), "plan": plan, "exp": int(time.time()) + 3600, "nonce": uuid.uuid4().hex},
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(body).decode().rstrip("=") + "." + _sign(body)


def read_checkout_session(token: str) -> dict[str, Any]:
    try:
        encoded, signature = token.rsplit(".", 1)
        body = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    except (ValueError, TypeError):
        raise BillingError("Invalid checkout session.") from None
    if not hmac.compare_digest(_sign(body), signature):
        raise BillingError("Invalid checkout session.")
    data = json.loads(body)
    if data["exp"] < time.time():
        raise BillingError("This checkout session has expired. Start again from the billing page.")
    return data


async def start_checkout(db: AsyncSession, organization: Organization, plan: PlanId) -> str:
    if plan not in PAID_PLANS:
        raise BillingError("Choose a paid plan.")
    subscription = await get_subscription(db, organization.id)
    if subscription.plan == plan and subscription.status == SubscriptionStatus.ACTIVE:
        raise BillingError(f"You are already on the {PLANS[plan].name} plan.")
    await db.commit()
    return f"{settings.frontend_url}/billing/checkout?session={create_checkout_session(organization.id, plan)}"


# --- Webhooks ------------------------------------------------------------------------------------


def sign_event(event: dict[str, Any], timestamp: int | None = None) -> tuple[bytes, str]:
    """What a provider does: body + "t=<ts>,v1=<hmac(ts.body)>" header."""
    body = json.dumps(event, separators=(",", ":")).encode()
    ts = timestamp or int(time.time())
    return body, f"t={ts},v1={_sign(f'{ts}.'.encode() + body)}"


def verify_webhook(body: bytes, header: str | None) -> dict[str, Any]:
    try:
        parts = dict(item.split("=", 1) for item in (header or "").split(","))
        ts, signature = int(parts["t"]), parts["v1"]
    except (ValueError, KeyError):
        raise InvalidWebhookError() from None
    if abs(time.time() - ts) > WEBHOOK_TOLERANCE_SECONDS:  # replayed old event
        raise InvalidWebhookError("Webhook timestamp out of tolerance.")
    if not hmac.compare_digest(_sign(f"{ts}.".encode() + body), signature):
        raise InvalidWebhookError()
    return json.loads(body)


async def handle_event(db: AsyncSession, event: dict[str, Any]) -> str:
    """Apply a (verified) provider event. Idempotent: an event id is applied once."""
    organization_id = uuid.UUID(event["organization_id"])
    inserted = await db.scalar(
        pg_insert(BillingEvent)
        .values(event_id=event["id"], type=event["type"], organization_id=organization_id)
        .on_conflict_do_nothing(index_elements=["event_id"])
        .returning(BillingEvent.id)
    )
    if inserted is None:  # already applied (provider retry, double click); nothing written
        return "duplicate"

    subscription = await get_subscription(db, organization_id, lock=True)
    now = utcnow()
    kind = event["type"]
    if kind in ("checkout.completed", "invoice.paid"):
        plan = PLANS[PlanId(event.get("plan", subscription.plan))]
        start = now if kind == "checkout.completed" else (subscription.current_period_end or now)
        subscription.plan = plan.id
        subscription.status = SubscriptionStatus.ACTIVE
        subscription.current_period_start = start
        subscription.current_period_end = start + PERIOD
        subscription.grace_until = None
        if kind == "checkout.completed":
            subscription.cancel_at_period_end = False
        subscription.provider = settings.billing_provider
        _invoice(db, organization_id, plan, InvoiceStatus.PAID, start, start + PERIOD, event)
    elif kind == "payment.failed":
        plan = PLANS[PlanId(event.get("plan", subscription.plan))]
        _invoice(db, organization_id, plan, InvoiceStatus.FAILED, None, None, event)
        if subscription.plan in PAID_PLANS and subscription.status == SubscriptionStatus.ACTIVE:
            subscription.status = SubscriptionStatus.PAST_DUE
            subscription.grace_until = now + timedelta(days=settings.billing_grace_days)
    elif kind == "subscription.canceled":
        _downgrade(subscription)
    else:
        logger.info("Ignored billing event type %s", kind)
    audit.record(
        db, organization_id, actor_id=None, action=f"billing.{kind}",
        details={"plan": subscription.plan, "status": subscription.status},
    )
    await db.commit()
    logger.info("Billing event applied", extra={"organization_id": str(organization_id), "type": kind})
    return "applied"


def _invoice(db, organization_id, plan: Plan, status, start, end, event) -> None:
    db.add(
        Invoice(
            organization_id=organization_id,
            plan=plan.id,
            amount_cents=plan.price_cents,
            currency=settings.billing_currency,
            status=status,
            period_start=start,
            period_end=end,
            provider_payment_id=event.get("payment_id"),
        )
    )


def _downgrade(subscription: Subscription) -> None:
    subscription.plan = PlanId.FREE
    subscription.status = SubscriptionStatus.ACTIVE
    subscription.current_period_start = subscription.current_period_end = None
    subscription.cancel_at_period_end = False
    subscription.grace_until = None


async def complete_dev_checkout(db: AsyncSession, organization_id: uuid.UUID, session: str, outcome: str) -> str:
    """The dev provider's checkout page result → a signed webhook-style event."""
    data = read_checkout_session(session)
    if data["org"] != str(organization_id):
        raise BillingError("This checkout session belongs to another organization.")
    event = {
        "id": f"evt_{data['nonce']}",
        "type": "checkout.completed" if outcome == "paid" else "payment.failed",
        "organization_id": data["org"],
        "plan": data["plan"],
        "payment_id": f"pay_{uuid.uuid4().hex[:16]}",
    }
    body, header = sign_event(event)
    return await handle_event(db, verify_webhook(body, header))


# --- Owner actions + renewals -------------------------------------------------------------------


async def cancel(db: AsyncSession, organization_id: uuid.UUID, actor_id: uuid.UUID | None = None) -> Subscription:
    subscription = await get_subscription(db, organization_id, lock=True)
    if subscription.plan not in PAID_PLANS:
        raise BillingError("The Free plan has nothing to cancel.")
    subscription.cancel_at_period_end = True
    audit.record(db, organization_id, actor_id=actor_id, action="billing.cancelled", details={"plan": subscription.plan})
    await db.commit()
    return subscription


async def resume(db: AsyncSession, organization_id: uuid.UUID, actor_id: uuid.UUID | None = None) -> Subscription:
    subscription = await get_subscription(db, organization_id, lock=True)
    if not subscription.cancel_at_period_end:
        raise BillingError("The subscription isn't cancelled.")
    subscription.cancel_at_period_end = False
    audit.record(db, organization_id, actor_id=actor_id, action="billing.resumed", details={"plan": subscription.plan})
    await db.commit()
    return subscription


async def run_renewals(db: AsyncSession, *, now: datetime | None = None) -> dict[str, int]:
    """Hourly (worker): end cancelled periods, downgrade unpaid ones after the
    grace period, renew the others (dev provider: simulated successful charge)."""
    now = now or utcnow()
    counts = {"downgraded": 0, "renewed": 0}
    due = (
        await db.scalars(
            select(Subscription)
            .where(Subscription.plan.in_([p.value for p in PAID_PLANS]))
            .with_for_update(skip_locked=True)
        )
    ).all()
    for subscription in due:
        if subscription.status == SubscriptionStatus.PAST_DUE:
            if subscription.grace_until and subscription.grace_until <= now:
                audit.record(db, subscription.organization_id, actor_id=None, action="billing.downgraded",
                             details={"from": subscription.plan, "reason": "unpaid"})
                _downgrade(subscription)
                counts["downgraded"] += 1
            continue
        if subscription.current_period_end is None or subscription.current_period_end > now:
            continue
        if subscription.cancel_at_period_end:
            audit.record(db, subscription.organization_id, actor_id=None, action="billing.downgraded",
                         details={"from": subscription.plan, "reason": "cancelled"})
            _downgrade(subscription)
            counts["downgraded"] += 1
        elif settings.billing_provider == "dev":
            plan = plan_of(subscription)
            start = subscription.current_period_end
            subscription.current_period_start, subscription.current_period_end = start, start + PERIOD
            _invoice(db, subscription.organization_id, plan, InvoiceStatus.PAID, start, start + PERIOD, {})
            counts["renewed"] += 1
    await db.commit()
    return counts
