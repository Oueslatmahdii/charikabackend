"""Invitations.

Organization side — /api/v1/organizations/{organization_id}/invitations
(permission `invitations:manage`: owners and admins; admins only for the
`employee` role):

    POST   ""                  invite an email with a role → 201 (email sent)
    GET    ""?status=pending   list
    POST   /{id}/resend        new link + new expiry date (old link stops working)
    DELETE /{id}               revoke a pending invitation

Invitee side — /api/v1/invitations (token from the email, in the BODY):

    POST /preview   no sign-in needed: organization, role, inviter, status
    POST /accept    signed in with the invited email → membership created
    POST /decline   signed in with the invited email

Invitee inbox - /api/v1/users/me/invitations (signed in, no link needed):

    GET  ""                   pending invitations addressed to my email
    POST /{id}/accept         join
    POST /{id}/decline
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.core.rate_limit import RateLimit
from app.api.deps import CurrentUser, DbSession, EmailSenderDep, OrgPermission
from app.api.routes.organizations import organization_read
from app.core.permissions import Permission
from app.models.invitation import Invitation, InvitationStatus
from app.schemas.errors import ErrorResponse
from app.schemas.member import (
    InvitationCreate,
    InvitationPreview,
    InvitationRead,
    InvitationToken,
    MyInvitation,
)
from app.schemas.organization import OrganizationRead
from app.schemas.pagination import Page, PaginationParams, pagination_params
from app.services import invitations as invitation_service
from app.services import verification as verification_service
from app.services.invitations import effective_status

CanManageInvitations = OrgPermission(Permission.INVITATIONS_MANAGE)

org_router = APIRouter(
    prefix="/organizations/{organization_id}/invitations",
    tags=["invitations"],
    responses={
        401: {"model": ErrorResponse, "description": "Not authenticated"},
        403: {"model": ErrorResponse, "description": "Role not allowed"},
        404: {"model": ErrorResponse, "description": "Organization or invitation not found"},
    },
)
public_router = APIRouter(prefix="/invitations", tags=["invitations"])
# The signed-in user's inbox (no link needed).
me_router = APIRouter(
    prefix="/users/me/invitations",
    tags=["invitations"],
    responses={401: {"model": ErrorResponse, "description": "Not authenticated"}},
)


def invitation_read(invitation: Invitation) -> InvitationRead:
    return InvitationRead(
        id=invitation.id,
        email=invitation.email,
        role=invitation.role,
        status=effective_status(invitation),
        expires_at=invitation.expires_at,
        invited_by_id=invitation.invited_by_id,
        created_at=invitation.created_at,
        responded_at=invitation.responded_at,
    )


# --- Organization side ----------------------------------------------------------------


@org_router.post(
    "",
    dependencies=[RateLimit("invite", 50, 3600, per="user")],
    response_model=InvitationRead,
    status_code=status.HTTP_201_CREATED,
    responses={409: {"model": ErrorResponse, "description": "Already a member / already invited"}},
)
async def create_invitation(
    body: InvitationCreate,
    ctx: CanManageInvitations,
    user: CurrentUser,
    db: DbSession,
    email_sender: EmailSenderDep,
) -> InvitationRead:
    invitation = await invitation_service.create_invitation(
        db, email_sender, ctx, user, email=body.email, role=body.role
    )
    return invitation_read(invitation)


@org_router.get("", response_model=Page[InvitationRead])
async def list_invitations(
    ctx: CanManageInvitations,
    db: DbSession,
    page: Annotated[PaginationParams, Depends(pagination_params)],
    status_filter: Annotated[
        InvitationStatus | None, Query(alias="status", description="Filter by status")
    ] = None,
) -> Page[InvitationRead]:
    """Newest first."""
    items, total = await invitation_service.list_invitations(db, ctx, page, status=status_filter)
    return Page(
        items=[invitation_read(i) for i in items],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@org_router.post(
    "/{invitation_id}/resend",
    dependencies=[RateLimit("invite_resend", 20, 3600, per="user")],
    response_model=InvitationRead,
    responses={409: {"model": ErrorResponse, "description": "Not pending"}},
)
async def resend_invitation(
    invitation_id: uuid.UUID,
    ctx: CanManageInvitations,
    user: CurrentUser,
    db: DbSession,
    email_sender: EmailSenderDep,
) -> InvitationRead:
    invitation = await invitation_service.resend_invitation(
        db, email_sender, ctx, user, invitation_id
    )
    return invitation_read(invitation)


@org_router.delete(
    "/{invitation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={409: {"model": ErrorResponse, "description": "Not pending"}},
)
async def revoke_invitation(
    invitation_id: uuid.UUID, ctx: CanManageInvitations, db: DbSession
) -> Response:
    await invitation_service.revoke_invitation(db, ctx, invitation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Invitee side ----------------------------------------------------------------------

_INVITEE_ERRORS = {
    403: {"model": ErrorResponse, "description": "Signed in with a different email"},
    404: {"model": ErrorResponse, "description": "Invalid invitation"},
    409: {"model": ErrorResponse, "description": "Already used / already a member"},
    410: {"model": ErrorResponse, "description": "Expired"},
}


@public_router.post(
    "/preview",
    dependencies=[RateLimit("invitation_token", 30, 600)],
    response_model=InvitationPreview,
    responses={404: {"model": ErrorResponse, "description": "Invalid invitation"}},
)
async def preview_invitation(body: InvitationToken, db: DbSession) -> InvitationPreview:
    """No sign-in needed: the invitee may not have an account yet."""
    invitation, organization, inviter = await invitation_service.preview(db, body.token)
    return InvitationPreview(
        organization_id=organization.id,
        organization_name=organization.name,
        email=invitation.email,
        role=invitation.role,
        status=effective_status(invitation),
        expires_at=invitation.expires_at,
        invited_by_name=inviter.full_name if inviter else None,
    )


@public_router.post(
    "/accept",
    dependencies=[RateLimit("invitation_token", 30, 600)],
    response_model=OrganizationRead,
    responses={401: {"model": ErrorResponse, "description": "Not authenticated"}, **_INVITEE_ERRORS},
)
async def accept_invitation(
    body: InvitationToken, user: CurrentUser, db: DbSession
) -> OrganizationRead:
    """Join the organization. Returns it, with your new role."""
    return organization_read(await invitation_service.accept(db, user, token=body.token))


@public_router.post(
    "/decline",
    dependencies=[RateLimit("invitation_token", 30, 600)],
    status_code=status.HTTP_204_NO_CONTENT,
    responses={401: {"model": ErrorResponse, "description": "Not authenticated"}, **_INVITEE_ERRORS},
)
async def decline_invitation(body: InvitationToken, user: CurrentUser, db: DbSession) -> Response:
    await invitation_service.decline(db, user, token=body.token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Invitee inbox ------------------------------------------------------------------------


@me_router.get("", response_model=list[MyInvitation])
async def my_invitations(user: CurrentUser, db: DbSession) -> list[MyInvitation]:
    """Pending invitations addressed to my email (newest first, at most 50)."""
    verification_service.require_verified(user)  # see services/verification.py
    rows = await invitation_service.list_for_user(db, user)
    return [
        MyInvitation(
            id=invitation.id,
            organization_id=organization.id,
            organization_name=organization.name,
            role=invitation.role,
            invited_by_name=inviter.full_name if inviter else None,
            expires_at=invitation.expires_at,
            created_at=invitation.created_at,
        )
        for invitation, organization, inviter in rows
    ]


@me_router.post(
    "/{invitation_id}/accept", response_model=OrganizationRead, responses=_INVITEE_ERRORS
)
async def accept_my_invitation(
    invitation_id: uuid.UUID, user: CurrentUser, db: DbSession
) -> OrganizationRead:
    verification_service.require_verified(user)
    return organization_read(
        await invitation_service.accept(db, user, invitation_id=invitation_id)
    )


@me_router.post(
    "/{invitation_id}/decline", status_code=status.HTTP_204_NO_CONTENT, responses=_INVITEE_ERRORS
)
async def decline_my_invitation(
    invitation_id: uuid.UUID, user: CurrentUser, db: DbSession
) -> Response:
    verification_service.require_verified(user)
    await invitation_service.decline(db, user, invitation_id=invitation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
