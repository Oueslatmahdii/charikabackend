"""Billing (Phase 13).

Organization side: /api/v1/organizations/{organization_id}/billing

| Endpoint            | Permission                                         |
|---------------------|----------------------------------------------------|
| GET    ""           | billing:read (owner, admin): plan, usage, invoices |
| POST   /checkout    | billing:manage (owner) → provider checkout URL     |
| POST   /cancel      | billing:manage — stays paid until the period ends  |
| POST   /resume      | billing:manage — undo a cancellation               |

Provider side: /api/v1/billing

    POST /webhook                 signed provider events (no user auth: HMAC instead)
    GET  /dev/sessions/{session}  dev provider's checkout page: what is being bought
    POST /dev/complete            dev provider's checkout page: pay / simulate a failure

Limits (402 `plan_limit_reached`) are enforced where things are ADDED:
uploads, invitations, AI questions.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Request
from sqlalchemy import select

from app.core.rate_limit import RateLimit
from app.api.deps import CurrentUser, DbSession, OrgPermission
from app.core.config import settings
from app.core.errors import NotFoundError, PermissionDeniedError
from app.core.permissions import Permission
from app.core.plans import PLANS, Plan
from app.models.billing import Invoice, Subscription
from app.models.organization import Organization
from app.schemas.billing import (
    BillingOverview,
    CheckoutRequest,
    CheckoutResponse,
    CheckoutSessionRead,
    DevCheckoutComplete,
    InvoiceRead,
    PlanRead,
    SubscriptionRead,
    UsageRead,
    WebhookAck,
)
from app.schemas.errors import ErrorResponse
from app.services import billing as billing_service
from app.services import organizations as org_service

org_router = APIRouter(
    prefix="/organizations/{organization_id}/billing",
    tags=["billing"],
    responses={
        401: {"model": ErrorResponse, "description": "Not authenticated"},
        403: {"model": ErrorResponse, "description": "Not allowed for this role"},
        404: {"model": ErrorResponse, "description": "Organization not found"},
    },
)
provider_router = APIRouter(prefix="/billing", tags=["billing"])

CanRead = OrgPermission(Permission.BILLING_READ)
CanManage = OrgPermission(Permission.BILLING_MANAGE)


def plan_read(plan: Plan) -> PlanRead:
    return PlanRead(
        id=plan.id,
        name=plan.name,
        price_cents=plan.price_cents,
        currency=settings.billing_currency,
        members=plan.members,
        documents=plan.documents,
        storage_mb=plan.storage_mb,
        questions_per_month=plan.questions_per_month,
        features=list(plan.features),
    )


def subscription_read(subscription: Subscription) -> SubscriptionRead:
    return SubscriptionRead(
        plan=plan_read(billing_service.plan_of(subscription)),
        status=subscription.status,
        current_period_start=subscription.current_period_start,
        current_period_end=subscription.current_period_end,
        cancel_at_period_end=subscription.cancel_at_period_end,
        grace_until=subscription.grace_until,
        provider=subscription.provider,
    )


@org_router.get("", response_model=BillingOverview)
async def billing_overview(ctx: CanRead, db: DbSession) -> BillingOverview:
    org_id = ctx.organization.id
    subscription = await billing_service.get_subscription(db, org_id)
    current = await billing_service.usage(db, org_id)
    invoices = (
        await db.scalars(
            select(Invoice)
            .where(Invoice.organization_id == org_id)
            .order_by(Invoice.created_at.desc())
            .limit(24)
        )
    ).all()
    await db.commit()  # the lazily created Free subscription
    return BillingOverview(
        subscription=subscription_read(subscription),
        usage=UsageRead(**current.__dict__),
        plans=[plan_read(p) for p in PLANS.values()],
        invoices=[InvoiceRead.model_validate(i) for i in invoices],
        can_manage=ctx.can(Permission.BILLING_MANAGE),
    )


@org_router.post("/checkout", response_model=CheckoutResponse)
async def checkout(body: CheckoutRequest, ctx: CanManage, db: DbSession) -> CheckoutResponse:
    """Start paying for a plan: returns the provider's checkout page URL."""
    url = await billing_service.start_checkout(db, ctx.organization, body.plan)
    return CheckoutResponse(checkout_url=url)


@org_router.post("/cancel", response_model=SubscriptionRead)
async def cancel(ctx: CanManage, db: DbSession) -> SubscriptionRead:
    return subscription_read(await billing_service.cancel(db, ctx.organization.id, ctx.membership.user_id))


@org_router.post("/resume", response_model=SubscriptionRead)
async def resume(ctx: CanManage, db: DbSession) -> SubscriptionRead:
    return subscription_read(await billing_service.resume(db, ctx.organization.id, ctx.membership.user_id))


# --- Provider side ---------------------------------------------------------------------------


@provider_router.post(
    "/webhook",
    dependencies=[RateLimit("webhook", 300, 60)],
    response_model=WebhookAck,
    responses={400: {"model": ErrorResponse, "description": "Invalid signature"}},
)
async def webhook(
    request: Request,
    db: DbSession,
    signature: Annotated[str | None, Header(alias="X-Charika-Signature")] = None,
) -> WebhookAck:
    """Payment provider → us. Authenticated by the HMAC signature, not a user."""
    event = billing_service.verify_webhook(await request.body(), signature)
    return WebhookAck(result=await billing_service.handle_event(db, event))


async def _session_owner_org(db, user, session: str) -> tuple[Organization, dict]:
    if settings.billing_provider != "dev":
        raise NotFoundError()
    data = billing_service.read_checkout_session(session)
    ctx = await org_service.get_context(db, user_id=user.id, organization_id=uuid.UUID(data["org"]))
    if ctx is None:
        raise NotFoundError("Organization not found.")
    if not ctx.can(Permission.BILLING_MANAGE):
        raise PermissionDeniedError()
    organization = ctx.organization
    return organization, data


@provider_router.get("/dev/sessions/{session}", response_model=CheckoutSessionRead)
async def dev_checkout_session(session: str, user: CurrentUser, db: DbSession) -> CheckoutSessionRead:
    organization, data = await _session_owner_org(db, user, session)
    return CheckoutSessionRead(
        organization_id=organization.id,
        organization_name=organization.name,
        plan=plan_read(PLANS[data["plan"]]),
    )


@provider_router.post("/dev/complete", response_model=WebhookAck)
async def dev_checkout_complete(body: DevCheckoutComplete, user: CurrentUser, db: DbSession) -> WebhookAck:
    """The dev checkout page's buttons: "Pay" or "Simulate a failed payment"."""
    organization, _ = await _session_owner_org(db, user, body.session)
    result = await billing_service.complete_dev_checkout(db, organization.id, body.session, body.outcome)
    return WebhookAck(result=result)
