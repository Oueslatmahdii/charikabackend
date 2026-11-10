"""Shared FastAPI dependencies.

Use the Annotated aliases in routes:

    async def endpoint(user: CurrentUser, db: DbSession): ...

Any route that takes `CurrentUser` is protected: without a valid access token
it never runs — the request stops here with 401.
"""

import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Path
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import (
    AuthenticationError,
    InvalidTokenError,
    NotFoundError,
    PermissionDeniedError,
)
from app.core.permissions import Permission, has_permission
from app.core.security import InvalidAccessToken, decode_access_token
from app.db.session import get_db
from app.models.user import User
from app.services import organizations as org_service
from app.services.email import EmailSender, get_email_sender
from app.services.organizations import OrgContext

DbSession = Annotated[AsyncSession, Depends(get_db)]
EmailSenderDep = Annotated[EmailSender, Depends(get_email_sender)]

# Reads "Authorization: Bearer <token>". auto_error=False: we raise our own
# error so the response uses the standard error format.
# It also adds the "Authorize" button to /docs.
_bearer = HTTPBearer(auto_error=False, description="Access token from /auth/login")


async def get_current_user(
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    if credentials is None:
        raise AuthenticationError()

    try:
        user_id = decode_access_token(credentials.credentials)
    except InvalidAccessToken:
        raise InvalidTokenError() from None

    # The token is valid, but the account may have been suspended or deleted
    # since it was issued: check the current state in the database.
    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise InvalidTokenError()
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


# --- Organization scoping (multi-tenancy) + permissions (RBAC) -----------------
#
# Every organization route has `{organization_id}` in its path and takes either
# OrgMember (any active member) or a dependency from `require_permission(...)`.
# They:
#   1. authenticate the user (CurrentUser),
#   2. load the organization THROUGH the user's active membership,
#   3. answer 404 if there is none — a non-member cannot even learn that the
#      organization exists (403 would confirm it),
#   4. answer 403 if the member's role lacks the permission
#      (role → permission table in app/core/permissions.py).
# Services then receive the OrgContext and filter every query by
# ctx.organization.id (see app/db/tenancy.py).


async def get_org_context(
    organization_id: Annotated[uuid.UUID, Path(description="Organization id")],
    user: CurrentUser,
    db: DbSession,
) -> OrgContext:
    ctx = await org_service.get_context(db, user_id=user.id, organization_id=organization_id)
    if ctx is None:
        raise NotFoundError("Organization not found.")
    return ctx


OrgMember = Annotated[OrgContext, Depends(get_org_context)]


def require_permission(permission: Permission) -> Callable[..., Awaitable[OrgContext]]:
    """Dependency factory: the current member's role must grant `permission`."""

    async def dependency(ctx: OrgMember) -> OrgContext:
        if not has_permission(ctx.role, permission):
            raise PermissionDeniedError()
        return ctx

    return dependency


def OrgPermission(permission: Permission):  # noqa: N802 — reads like a type in signatures
    """`ctx: OrgPermission(Permission.ORG_UPDATE)` in a route signature."""
    return Annotated[OrgContext, Depends(require_permission(permission))]
