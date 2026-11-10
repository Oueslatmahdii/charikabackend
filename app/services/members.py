"""Membership management: list, remove, leave, suspend/reactivate, change role.

Rules enforced here (the routes only do a first, cheap permission check):

* Permissions come from the role (app/core/permissions.py).
* Hierarchy: you may only act on members your role can manage
  (owners → everyone, admins → employees).
* You can't change or remove YOURSELF through these operations (use `leave`).
* Every organization keeps at least one ACTIVE OWNER ("last owner" rule).

Concurrency: two owners demoting each other at the same instant could both see
"there is another owner" and leave the organization with none. So every change
first LOCKS THE ORGANIZATION ROW (SELECT ... FOR UPDATE): changes to one
organization's memberships run one after the other, and each one re-reads the
current state after acquiring the lock.
"""

import logging
import uuid

from sqlalchemy import case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import audit
from app.core.errors import (
    CannotModifySelfError,
    LastOwnerError,
    NotFoundError,
    PermissionDeniedError,
)
from app.core.permissions import Permission, can_manage_role, has_permission
from app.db.tenancy import tenant_select
from app.models.organization import Membership, MembershipRole, MembershipStatus, Organization
from app.models.user import User
from app.schemas.pagination import PaginationParams, paginate
from app.services.notifications import notify
from app.services.organizations import OrgContext

logger = logging.getLogger(__name__)

# Owners first, then admins, then employees.
_ROLE_ORDER = case(
    {MembershipRole.OWNER: 0, MembershipRole.ADMIN: 1, MembershipRole.EMPLOYEE: 2},
    value=Membership.role,
)


async def list_members(
    db: AsyncSession, ctx: OrgContext, page: PaginationParams
) -> tuple[list[tuple[Membership, User]], int]:
    stmt = (
        tenant_select(Membership, ctx.organization.id, User)
        .join(User, User.id == Membership.user_id)
        .order_by(_ROLE_ORDER, User.full_name, Membership.id)
    )
    return await paginate(db, stmt, page)


# --- Helpers -----------------------------------------------------------------------


async def _lock_and_reload_actor(db: AsyncSession, ctx: OrgContext) -> Membership:
    """Lock the organization, then re-read the actor's membership.

    While we waited for the lock, another request may have demoted, suspended
    or removed the actor, or deleted the organization: decide on fresh data.
    """
    organization = await db.scalar(
        select(Organization)
        .where(Organization.id == ctx.organization.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if organization is None or organization.is_deleted:
        raise NotFoundError("Organization not found.")

    actor = await db.scalar(
        select(Membership)
        .where(Membership.id == ctx.membership.id)
        .execution_options(populate_existing=True)
    )
    if actor is None or not actor.is_active:
        raise NotFoundError("Organization not found.")
    return actor


async def _get_target(
    db: AsyncSession, organization_id: uuid.UUID, membership_id: uuid.UUID
) -> Membership:
    # tenant_select: a membership id from ANOTHER organization is simply "not found".
    target = await db.scalar(
        tenant_select(Membership, organization_id)
        .where(Membership.id == membership_id)
        .execution_options(populate_existing=True)
    )
    if target is None:
        raise NotFoundError("Member not found.")
    return target


async def _ensure_another_active_owner(db: AsyncSession, target: Membership) -> None:
    """Raise if `target` is the organization's only active owner."""
    if target.role != MembershipRole.OWNER or not target.is_active:
        return  # not an active owner: removing/changing it can't lose the last owner
    others = await db.scalar(
        select(func.count())
        .select_from(Membership)
        .where(
            Membership.organization_id == target.organization_id,
            Membership.role == MembershipRole.OWNER,
            Membership.status == MembershipStatus.ACTIVE,
            Membership.id != target.id,
        )
    )
    if not others:
        raise LastOwnerError()


def _require(actor: Membership, permission: Permission) -> None:
    if not has_permission(actor.role, permission):
        raise PermissionDeniedError()


def _require_can_manage(actor: Membership, target: Membership) -> None:
    if target.id == actor.id:
        raise CannotModifySelfError()
    if not can_manage_role(actor.role, target.role):
        raise PermissionDeniedError("Your role can't manage this member.")


# --- Operations ----------------------------------------------------------------------


async def remove_member(db: AsyncSession, ctx: OrgContext, membership_id: uuid.UUID) -> None:
    actor = await _lock_and_reload_actor(db, ctx)
    _require(actor, Permission.MEMBERS_MANAGE)
    target = await _get_target(db, ctx.organization.id, membership_id)
    _require_can_manage(actor, target)
    await _ensure_another_active_owner(db, target)

    await db.execute(delete(Membership).where(Membership.id == target.id))
    audit.record(
        db, ctx.organization.id, actor_id=actor.user_id, action="member.removed",
        target=("user", target.user_id), details={"role": target.role},
    )
    await db.commit()
    logger.info(
        "Member removed",
        extra={"organization_id": str(ctx.organization.id), "membership_id": str(target.id)},
    )


async def leave(db: AsyncSession, ctx: OrgContext) -> None:
    actor = await _lock_and_reload_actor(db, ctx)
    await _ensure_another_active_owner(db, actor)

    await db.execute(delete(Membership).where(Membership.id == actor.id))
    audit.record(db, ctx.organization.id, actor_id=actor.user_id, action="member.left", target=("user", actor.user_id))
    await db.commit()
    logger.info(
        "Member left",
        extra={"organization_id": str(ctx.organization.id), "user_id": str(actor.user_id)},
    )


async def update_member(
    db: AsyncSession,
    ctx: OrgContext,
    membership_id: uuid.UUID,
    *,
    role: MembershipRole | None,
    status: MembershipStatus | None,
) -> tuple[Membership, User]:
    """Change a member's role (owner only) and/or status (suspend/reactivate)."""
    actor = await _lock_and_reload_actor(db, ctx)
    target = await _get_target(db, ctx.organization.id, membership_id)

    role_changes = role is not None and role != target.role
    status_changes = status is not None and status != target.status
    if role_changes:
        _require(actor, Permission.MEMBERS_CHANGE_ROLE)
    if status_changes:
        _require(actor, Permission.MEMBERS_MANAGE)
    if role_changes or status_changes:
        _require_can_manage(actor, target)

        stays_active_owner = (role or target.role) == MembershipRole.OWNER and (
            status or target.status
        ) == MembershipStatus.ACTIVE
        if not stays_active_owner:
            await _ensure_another_active_owner(db, target)

        if role_changes:
            audit.record(
                db, ctx.organization.id, actor_id=actor.user_id, action="member.role_changed",
                target=("user", target.user_id), details={"from": target.role, "to": role},
            )
            target.role = role
            notify(
                db,
                user_id=target.user_id,
                organization_id=ctx.organization.id,
                kind="role_changed",
                title=f"Your role in {ctx.organization.name} is now {role}",
                link=f"/organizations/{ctx.organization.id}",
            )
        if status_changes:
            audit.record(
                db, ctx.organization.id, actor_id=actor.user_id,
                action="member.suspended" if status == MembershipStatus.SUSPENDED else "member.reactivated",
                target=("user", target.user_id),
            )
            target.status = status
        await db.commit()
        logger.info(
            "Member updated",
            extra={
                "organization_id": str(ctx.organization.id),
                "membership_id": str(target.id),
                "role": target.role,
                "status": target.status,
            },
        )

    user = await db.get(User, target.user_id)
    assert user is not None  # FK: a membership always has a user
    return target, user
