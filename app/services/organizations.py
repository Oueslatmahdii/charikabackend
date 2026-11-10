"""Organization business logic.

Access rule used everywhere: a user "can see" an organization only through an
ACTIVE membership in a NOT-deleted organization. Every lookup below goes
through `get_context()`, which applies that rule in a single query.
"""

import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import audit
from app.core.permissions import Permission, has_permission
from app.db.mixins import utcnow
from app.models.organization import Membership, MembershipRole, MembershipStatus, Organization
from app.models.user import User
from app.schemas.pagination import PaginationParams, paginate

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OrgContext:
    """The organization of the current request + the current user's membership in it."""

    organization: Organization
    membership: Membership

    @property
    def role(self) -> MembershipRole:
        return MembershipRole(self.membership.role)

    def can(self, permission: Permission) -> bool:
        return has_permission(self.role, permission)


def _visible_to(user_id: uuid.UUID) -> Select[tuple[Organization, Membership]]:
    return (
        select(Organization, Membership)
        .join(Membership, Membership.organization_id == Organization.id)
        .where(
            Membership.user_id == user_id,
            Membership.status == MembershipStatus.ACTIVE,
            Organization.deleted_at.is_(None),
        )
    )


async def get_context(
    db: AsyncSession, *, user_id: uuid.UUID, organization_id: uuid.UUID
) -> OrgContext | None:
    """None if the organization does not exist, is deleted, or the user is not
    an active member — the caller cannot tell these cases apart (on purpose)."""
    row = (await db.execute(_visible_to(user_id).where(Organization.id == organization_id))).first()
    return OrgContext(*row) if row else None


async def create_organization(db: AsyncSession, user: User, *, name: str) -> OrgContext:
    """Create the organization AND the creator's owner membership atomically:
    an organization without an owner can never exist, even if the second
    INSERT fails (one commit = all or nothing)."""
    organization = Organization(name=name)
    db.add(organization)
    await db.flush()  # sends the INSERT (inside the transaction) → organization.id is known

    membership = Membership(
        organization_id=organization.id, user_id=user.id, role=MembershipRole.OWNER
    )
    db.add(membership)
    audit.record(db, organization.id, actor_id=user.id, action="organization.created", details={"name": name})
    await db.commit()

    logger.info(
        "Organization created",
        extra={"organization_id": str(organization.id), "user_id": str(user.id)},
    )
    return OrgContext(organization, membership)


async def list_for_user(
    db: AsyncSession, user_id: uuid.UUID, page: PaginationParams
) -> tuple[list[OrgContext], int]:
    stmt = _visible_to(user_id).order_by(Organization.name, Organization.id)
    rows, total = await paginate(db, stmt, page)
    return [OrgContext(*row) for row in rows], total


async def update_organization(db: AsyncSession, ctx: OrgContext, *, name: str | None) -> OrgContext:
    if name is not None and name != ctx.organization.name:
        audit.record(
            db, ctx.organization.id, actor_id=ctx.membership.user_id, action="organization.renamed",
            details={"from": ctx.organization.name, "to": name},
        )
        ctx.organization.name = name
    await db.commit()
    return ctx


async def delete_organization(db: AsyncSession, ctx: OrgContext, *, by: User) -> None:
    """Soft delete: hidden from everyone immediately, data kept for now
    (a later cleanup job can erase it for good)."""
    ctx.organization.deleted_at = utcnow()
    audit.record(db, ctx.organization.id, actor_id=by.id, action="organization.deleted")
    await db.commit()
    logger.info(
        "Organization deleted",
        extra={"organization_id": str(ctx.organization.id), "user_id": str(by.id)},
    )
