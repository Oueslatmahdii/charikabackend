"""Members of an organization: /api/v1/organizations/{organization_id}/members

| Action                         | Permission           | Extra rules                       |
|--------------------------------|----------------------|-----------------------------------|
| GET    /members                | members:read (all)   |                                   |
| DELETE /members/me             | any member (leave)   | last active owner can't leave     |
| PATCH  /members/{id} status    | members:manage       | hierarchy; not yourself           |
| PATCH  /members/{id} role      | members:change_role  | owner only; not yourself          |
| DELETE /members/{id}           | members:manage       | hierarchy; not yourself           |

"Hierarchy": owners manage everyone, admins manage employees only.
Every organization always keeps at least one active owner (409 `last_owner`).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.api.deps import DbSession, OrgMember, OrgPermission
from app.core.permissions import Permission
from app.models.organization import Membership
from app.models.user import User
from app.schemas.errors import ErrorResponse
from app.schemas.member import MemberRead, MemberUpdate
from app.schemas.pagination import Page, PaginationParams, pagination_params
from app.services import members as member_service

router = APIRouter(
    prefix="/organizations/{organization_id}/members",
    tags=["members"],
    responses={
        401: {"model": ErrorResponse, "description": "Not authenticated"},
        404: {"model": ErrorResponse, "description": "Organization or member not found"},
    },
)

CanReadMembers = OrgPermission(Permission.MEMBERS_READ)
CanManageMembers = OrgPermission(Permission.MEMBERS_MANAGE)

_RULES = {
    400: {"model": ErrorResponse, "description": "Cannot modify yourself"},
    403: {"model": ErrorResponse, "description": "Role not allowed"},
    409: {"model": ErrorResponse, "description": "Would leave no active owner"},
}


def member_read(membership: Membership, user: User) -> MemberRead:
    return MemberRead(
        id=membership.id,
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=membership.role,
        status=membership.status,
        joined_at=membership.created_at,
    )


@router.get("", response_model=Page[MemberRead])
async def list_members(
    ctx: CanReadMembers,
    db: DbSession,
    page: Annotated[PaginationParams, Depends(pagination_params)],
) -> Page[MemberRead]:
    """Members, owners first, then by name. Includes suspended members."""
    rows, total = await member_service.list_members(db, ctx, page)
    return Page(
        items=[member_read(m, u) for m, u in rows], total=total, limit=page.limit, offset=page.offset
    )


# Declared before /{membership_id} so "me" is never parsed as an id.
@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT, responses=_RULES)
async def leave_organization(ctx: OrgMember, db: DbSession) -> Response:
    """Leave the organization (the last active owner must name another owner first)."""
    await member_service.leave(db, ctx)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/{membership_id}", response_model=MemberRead, responses=_RULES)
async def update_member(
    membership_id: uuid.UUID, body: MemberUpdate, ctx: CanManageMembers, db: DbSession
) -> MemberRead:
    membership, user = await member_service.update_member(
        db, ctx, membership_id, role=body.role, status=body.status
    )
    return member_read(membership, user)


@router.delete("/{membership_id}", status_code=status.HTTP_204_NO_CONTENT, responses=_RULES)
async def remove_member(membership_id: uuid.UUID, ctx: CanManageMembers, db: DbSession) -> Response:
    await member_service.remove_member(db, ctx, membership_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
