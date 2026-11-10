"""Organization request/response schemas."""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

from app.core.permissions import Permission
from app.models.organization import MembershipRole

OrganizationName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]


class OrganizationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: OrganizationName


class OrganizationUpdate(BaseModel):
    """PATCH — only the fields that are sent are changed."""

    model_config = ConfigDict(extra="forbid")

    name: OrganizationName | None = None


class OrganizationRead(BaseModel):
    """An organization as seen by one member: includes THAT member's role,
    so the frontend knows which actions to show."""

    id: uuid.UUID
    name: str
    role: MembershipRole
    # What THIS member may do (e.g. "members:manage"). Lets the frontend show
    # only the actions that will work; the backend still checks every request.
    permissions: list[Permission]
    created_at: datetime
    updated_at: datetime
