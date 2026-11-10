"""Organization endpoints: /api/v1/organizations...

| Action  | Permission (see app/core/permissions.py) |
|---------|-------------------------------------------|
| create  | any authenticated user (becomes owner)    |
| list    | own active memberships only               |
| read    | org:read (every member)                   |
| update  | org:update (owner, admin)                 |
| delete  | org:delete (owner)                        |

Non-members always get 404, never 403.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.core.rate_limit import RateLimit
from app.api.deps import CurrentUser, DbSession, OrgMember, OrgPermission
from app.core.permissions import Permission, permissions_for
from app.schemas.errors import ErrorResponse
from app.schemas.organization import OrganizationCreate, OrganizationRead, OrganizationUpdate
from app.schemas.pagination import Page, PaginationParams, pagination_params
from app.services import organizations as org_service
from app.services.organizations import OrgContext

router = APIRouter(
    prefix="/organizations",
    tags=["organizations"],
    responses={401: {"model": ErrorResponse, "description": "Not authenticated"}},
)

CanUpdate = OrgPermission(Permission.ORG_UPDATE)
CanDelete = OrgPermission(Permission.ORG_DELETE)

_NOT_FOUND = {404: {"model": ErrorResponse, "description": "Not found or not a member"}}
_FORBIDDEN = {403: {"model": ErrorResponse, "description": "Role not allowed"}}


def organization_read(ctx: OrgContext) -> OrganizationRead:
    org = ctx.organization
    return OrganizationRead(
        id=org.id,
        name=org.name,
        role=ctx.role,
        permissions=permissions_for(ctx.role),
        created_at=org.created_at,
        updated_at=org.updated_at,
    )


@router.post("", response_model=OrganizationRead, status_code=status.HTTP_201_CREATED, dependencies=[RateLimit("create_org", 20, 3600, per="user")])
async def create_organization(
    body: OrganizationCreate, user: CurrentUser, db: DbSession
) -> OrganizationRead:
    """Create an organization. The creator becomes its first `owner`."""
    return organization_read(await org_service.create_organization(db, user, name=body.name))


@router.get("", response_model=Page[OrganizationRead])
async def list_my_organizations(
    user: CurrentUser,
    db: DbSession,
    page: Annotated[PaginationParams, Depends(pagination_params)],
) -> Page[OrganizationRead]:
    """Organizations the current user is an active member of, by name."""
    items, total = await org_service.list_for_user(db, user.id, page)
    return Page(items=[organization_read(c) for c in items], total=total, limit=page.limit, offset=page.offset)


@router.get("/{organization_id}", response_model=OrganizationRead, responses=_NOT_FOUND)
async def read_organization(ctx: OrgMember) -> OrganizationRead:
    return organization_read(ctx)


@router.patch(
    "/{organization_id}", response_model=OrganizationRead, responses={**_NOT_FOUND, **_FORBIDDEN}
)
async def update_organization(
    body: OrganizationUpdate, ctx: CanUpdate, db: DbSession
) -> OrganizationRead:
    return organization_read(await org_service.update_organization(db, ctx, name=body.name))


@router.delete(
    "/{organization_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**_NOT_FOUND, **_FORBIDDEN},
)
async def delete_organization(ctx: CanDelete, user: CurrentUser, db: DbSession) -> Response:
    """Delete the organization (soft delete: it disappears for every member at once)."""
    await org_service.delete_organization(db, ctx, by=user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
