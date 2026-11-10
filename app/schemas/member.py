"""Membership and invitation schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.invitation import InvitationStatus
from app.models.organization import MembershipRole, MembershipStatus
from app.schemas.user import NormalizedEmail

# --- Members ---------------------------------------------------------------------------


class MemberRead(BaseModel):
    id: uuid.UUID  # the MEMBERSHIP id (use it in /members/{id})
    user_id: uuid.UUID
    email: str
    full_name: str
    role: MembershipRole
    status: MembershipStatus
    joined_at: datetime


class MemberUpdate(BaseModel):
    """PATCH a member: change the role (owner only) and/or suspend/reactivate."""

    model_config = ConfigDict(extra="forbid")

    role: MembershipRole | None = None
    status: MembershipStatus | None = None


# --- Invitations -------------------------------------------------------------------------


class InvitationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: NormalizedEmail
    role: MembershipRole = MembershipRole.EMPLOYEE


class InvitationRead(BaseModel):
    """Never contains the token: it only exists in the email."""

    id: uuid.UUID
    email: str
    role: MembershipRole
    status: InvitationStatus  # effective: a pending invitation past its date is "expired"
    expires_at: datetime
    invited_by_id: uuid.UUID | None
    created_at: datetime
    responded_at: datetime | None


class InvitationToken(BaseModel):
    """The token from the email link — sent in the body, never in the URL."""

    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=200)


class InvitationPreview(BaseModel):
    """What an invitee sees before accepting (shown on the invitation page)."""

    organization_id: uuid.UUID
    organization_name: str
    email: str
    role: MembershipRole
    status: InvitationStatus
    expires_at: datetime
    invited_by_name: str | None


class MyInvitation(BaseModel):
    """An invitation in the signed-in user's inbox (GET /users/me/invitations)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    organization_name: str
    role: MembershipRole
    invited_by_name: str | None
    expires_at: datetime
    created_at: datetime
