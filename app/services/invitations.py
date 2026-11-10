"""Invitations: invite by email, list, revoke, resend, accept, decline.

Security model
--------------
* The link in the email contains a 256-bit random token; only its SHA-256 hash
  is stored. Having the token proves access to the invited mailbox.
* Accepting also requires being signed in with an account whose email is the
  invited one. A forwarded or leaked link is useless to anyone else.
* Signed-in users ALSO see the pending invitations addressed to their account
  email ("Your invitations" inbox) and can accept them by id - no link needed.
  KNOWN TRADE-OFF until email verification (Phase 12): someone who registers
  with another person's address would see that person's invitations. Phase 12
  must require a verified email for the inbox (the emailed link stays safe).
* Tokens travel in request BODIES (never in URLs), so they don't end up in
  access logs, browser history or Referer headers.
"""

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.services import audit
from app.core.config import settings
from app.services import billing
from app.core.errors import (
    AlreadyMemberError,
    InvalidInvitationError,
    InvitationEmailMismatchError,
    InvitationExpiredError,
    InvitationNotPendingError,
    InvitationPendingError,
    NotFoundError,
    PermissionDeniedError,
)
from app.core.permissions import assignable_roles
from app.core.security import generate_token, hash_token
from app.db.mixins import utcnow
from app.db.tenancy import tenant_select
from app.models.invitation import Invitation, InvitationStatus
from app.models.organization import Membership, MembershipRole, Organization
from app.models.user import User
from app.schemas.pagination import PaginationParams, paginate
from app.services import email_templates
from app.services.email import EmailMessage, EmailSender
from app.services.notifications import notify
from app.services.organizations import OrgContext

logger = logging.getLogger(__name__)


def effective_status(invitation: Invitation, now: datetime | None = None) -> InvitationStatus:
    """A pending invitation past its expiry date IS expired, even if the row
    hasn't been updated yet (nothing runs in the background to update it)."""
    if invitation.status == InvitationStatus.PENDING and invitation.expires_at <= (
        now or utcnow()
    ):
        return InvitationStatus.EXPIRED
    return InvitationStatus(invitation.status)


def _require_assignable(ctx: OrgContext, role: MembershipRole | str) -> None:
    if MembershipRole(role) not in assignable_roles(ctx.role):
        raise PermissionDeniedError("Your role can't invite people with this role.")


def _new_token(invitation: Invitation, now: datetime) -> str:
    raw = generate_token()
    invitation.token_hash = hash_token(raw)
    invitation.expires_at = now + timedelta(days=settings.invitation_expire_days)
    return raw


async def _send(
    sender: EmailSender, invitation: Invitation, organization: Organization, inviter: User, raw: str
) -> None:
    link = f"{settings.frontend_url}/invitations/accept?token={raw}"
    email = email_templates.invitation(
        inviter.full_name, organization.name, invitation.role, link, settings.invitation_expire_days
    )
    await sender.send(
        EmailMessage(
            to=invitation.email,
            subject=email.subject,
            body=email.text,
            html=email.html,
            category="invitation",
        )
    )


# --- Organization side (owner/admin) ----------------------------------------------


async def create_invitation(
    db: AsyncSession,
    sender: EmailSender,
    ctx: OrgContext,
    inviter: User,
    *,
    email: str,
    role: MembershipRole,
) -> Invitation:
    _require_assignable(ctx, role)
    org_id = ctx.organization.id
    email = email.lower()
    now = utcnow()

    already_member = await db.scalar(
        select(Membership.id)
        .join(User, User.id == Membership.user_id)
        .where(Membership.organization_id == org_id, User.email == email)
    )
    if already_member:
        raise AlreadyMemberError()

    previous = await db.scalar(
        tenant_select(Invitation, org_id)
        .where(Invitation.email == email, Invitation.status == InvitationStatus.PENDING)
        .with_for_update()
    )
    if previous is not None:
        if effective_status(previous, now) == InvitationStatus.PENDING:
            raise InvitationPendingError()
        previous.status = InvitationStatus.EXPIRED  # frees the "one pending" slot
    await billing.check_can_add_member(db, org_id)  # plan limits (members + pending invitations)

    invitation = Invitation(
        organization_id=org_id, email=email, role=role, invited_by_id=inviter.id
    )
    raw = _new_token(invitation, now)
    db.add(invitation)
    # Existing VERIFIED account: also show it in their notifications.
    invitee = await db.scalar(select(User).where(User.email == email, User.email_verified_at.is_not(None)))
    if invitee is not None:
        notify(
            db,
            user_id=invitee.id,
            kind="invitation_received",
            title=f"{inviter.full_name} invited you to {ctx.organization.name}",
            body=f"Role: {role}",
            link="/dashboard",
        )
    audit.record(
        db, org_id, actor_id=inviter.id, action="invitation.created", target=("email", email), details={"role": role}
    )
    try:
        await db.commit()
    except IntegrityError:
        # Two admins inviting the same email at the same moment: the partial
        # unique index lets only one pending invitation exist.
        await db.rollback()
        raise InvitationPendingError() from None

    await _send(sender, invitation, ctx.organization, inviter, raw)
    logger.info(
        "Invitation created",
        extra={"organization_id": str(org_id), "invitation_id": str(invitation.id)},
    )
    return invitation


async def list_invitations(
    db: AsyncSession,
    ctx: OrgContext,
    page: PaginationParams,
    *,
    status: InvitationStatus | None = None,
) -> tuple[list[Invitation], int]:
    now = utcnow()
    stmt = tenant_select(Invitation, ctx.organization.id)
    # Filter on the EFFECTIVE status (a pending row past its date is "expired").
    if status == InvitationStatus.PENDING:
        stmt = stmt.where(Invitation.status == status, Invitation.expires_at > now)
    elif status == InvitationStatus.EXPIRED:
        stmt = stmt.where(
            or_(
                Invitation.status == status,
                and_(Invitation.status == InvitationStatus.PENDING, Invitation.expires_at <= now),
            )
        )
    elif status is not None:
        stmt = stmt.where(Invitation.status == status)
    return await paginate(db, stmt.order_by(Invitation.created_at.desc(), Invitation.id), page)


async def _get_for_update(db: AsyncSession, ctx: OrgContext, invitation_id: uuid.UUID) -> Invitation:
    invitation = await db.scalar(
        tenant_select(Invitation, ctx.organization.id)
        .where(Invitation.id == invitation_id)
        .with_for_update()
    )
    if invitation is None:
        raise NotFoundError("Invitation not found.")
    # Admins can't touch invitations for roles they couldn't have created.
    _require_assignable(ctx, invitation.role)
    return invitation


async def revoke_invitation(db: AsyncSession, ctx: OrgContext, invitation_id: uuid.UUID) -> None:
    invitation = await _get_for_update(db, ctx, invitation_id)
    if invitation.status != InvitationStatus.PENDING:
        raise InvitationNotPendingError()
    invitation.status = InvitationStatus.REVOKED
    invitation.responded_at = utcnow()
    audit.record(
        db, ctx.organization.id, actor_id=ctx.membership.user_id, action="invitation.revoked",
        target=("email", invitation.email),
    )
    await db.commit()


async def resend_invitation(
    db: AsyncSession, sender: EmailSender, ctx: OrgContext, inviter: User, invitation_id: uuid.UUID
) -> Invitation:
    """New link (the old one stops working) + a fresh expiry date.
    Also works on a pending invitation that has expired."""
    invitation = await _get_for_update(db, ctx, invitation_id)
    if invitation.status != InvitationStatus.PENDING:
        raise InvitationNotPendingError()
    raw = _new_token(invitation, utcnow())
    await db.commit()
    await _send(sender, invitation, ctx.organization, inviter, raw)
    return invitation


# --- Invitee side (token from the email) ---------------------------------------------


async def _get_invitation(
    db: AsyncSession, *conditions: Any, lock: bool = False
) -> tuple[Invitation, Organization]:
    stmt = (
        select(Invitation, Organization)
        .join(Organization, Organization.id == Invitation.organization_id)
        .where(Organization.deleted_at.is_(None), *conditions)
    )
    if lock:
        stmt = stmt.with_for_update(of=Invitation)  # no double accept in parallel
    row = (await db.execute(stmt)).first()
    if row is None:
        raise InvalidInvitationError()
    return row[0], row[1]


def _target(token: str | None, invitation_id: uuid.UUID | None, user: User | None) -> list[Any]:
    """Find an invitation by its emailed token, or by id in the user's own inbox.

    By id, the invitation must be addressed to the user's email: someone else's
    invitation id is simply "invalid" (404) - nothing about it is revealed.
    """
    if token is not None:
        return [Invitation.token_hash == hash_token(token)]
    assert invitation_id is not None and user is not None
    return [Invitation.id == invitation_id, Invitation.email == user.email]


async def preview(db: AsyncSession, token: str) -> tuple[Invitation, Organization, User | None]:
    """What the invitation page shows before the person decides."""
    invitation, organization = await _get_invitation(db, *_target(token, None, None))
    inviter = await db.get(User, invitation.invited_by_id) if invitation.invited_by_id else None
    return invitation, organization, inviter


async def list_for_user(
    db: AsyncSession, user: User
) -> list[tuple[Invitation, Organization, User | None]]:
    """The user's inbox: pending, unexpired invitations addressed to their email,
    for organizations they're not already in."""
    inviter = aliased(User)
    already_member = (
        select(Membership.id)
        .where(Membership.organization_id == Invitation.organization_id)
        .where(Membership.user_id == user.id)
        .exists()
    )
    rows = await db.execute(
        select(Invitation, Organization, inviter)
        .join(Organization, Organization.id == Invitation.organization_id)
        .outerjoin(inviter, inviter.id == Invitation.invited_by_id)
        .where(
            Invitation.email == user.email,
            Invitation.status == InvitationStatus.PENDING,
            Invitation.expires_at > utcnow(),
            Organization.deleted_at.is_(None),
            ~already_member,
        )
        .order_by(Invitation.created_at.desc())
        .limit(50)
    )
    return [(i, o, u) for i, o, u in rows.all()]


async def _respondable(
    db: AsyncSession,
    user: User,
    *,
    token: str | None = None,
    invitation_id: uuid.UUID | None = None,
) -> tuple[Invitation, Organization]:
    invitation, organization = await _get_invitation(
        db, *_target(token, invitation_id, user), lock=True
    )
    now = utcnow()
    status = effective_status(invitation, now)
    if status == InvitationStatus.EXPIRED and invitation.status == InvitationStatus.PENDING:
        invitation.status = InvitationStatus.EXPIRED
        await db.commit()
    if status == InvitationStatus.EXPIRED:
        raise InvitationExpiredError()
    if status != InvitationStatus.PENDING:
        raise InvitationNotPendingError()
    if user.email != invitation.email:
        raise InvitationEmailMismatchError()
    return invitation, organization


async def accept(
    db: AsyncSession,
    user: User,
    *,
    token: str | None = None,
    invitation_id: uuid.UUID | None = None,
) -> OrgContext:
    """Accept by emailed token, or by id from the user's inbox."""
    invitation, organization = await _respondable(
        db, user, token=token, invitation_id=invitation_id
    )

    existing = await db.scalar(
        select(Membership.id).where(
            Membership.organization_id == organization.id, Membership.user_id == user.id
        )
    )
    if existing:
        raise AlreadyMemberError("You are already a member of this organization.")

    membership = Membership(organization_id=organization.id, user_id=user.id, role=invitation.role)
    db.add(membership)
    if token is not None and user.email_verified_at is None:
        user.email_verified_at = utcnow()  # the emailed link proves mailbox access
    if invitation.invited_by_id and invitation.invited_by_id != user.id:
        notify(
            db,
            user_id=invitation.invited_by_id,
            organization_id=organization.id,
            kind="member_joined",
            title=f"{user.full_name} joined {organization.name}",
            body=f"Accepted your invitation as {invitation.role}.",
            link=f"/organizations/{organization.id}/team",
        )
    invitation.status = InvitationStatus.ACCEPTED
    invitation.responded_at = utcnow()
    audit.record(
        db, organization.id, actor_id=user.id, action="invitation.accepted",
        target=("user", user.id), details={"role": invitation.role},
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise AlreadyMemberError("You are already a member of this organization.") from None

    logger.info(
        "Invitation accepted",
        extra={"organization_id": str(organization.id), "user_id": str(user.id)},
    )
    return OrgContext(organization, membership)


async def decline(
    db: AsyncSession,
    user: User,
    *,
    token: str | None = None,
    invitation_id: uuid.UUID | None = None,
) -> None:
    invitation, _ = await _respondable(db, user, token=token, invitation_id=invitation_id)
    invitation.status = InvitationStatus.DECLINED
    invitation.responded_at = utcnow()
    await db.commit()
