"""User request/response schemas and shared field types.

Input schemas use `extra="forbid"`: unknown fields are rejected with 422
instead of silently ignored. That makes it impossible to sneak in protected
fields such as `status` or `email` through the profile-update endpoint.
"""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field, StringConstraints

# --- Reusable field types ------------------------------------------------------

# Validated email, then lowercased: "Ali@Example.COM" and "ali@example.com"
# are the same account.
NormalizedEmail = Annotated[EmailStr, AfterValidator(str.lower)]

# NIST guidance: length matters, forced complexity rules don't help much.
# Max 128: hashing a 10 MB "password" would be a cheap denial-of-service attack.
NewPassword = Annotated[str, Field(min_length=8, max_length=128)]

# Spaces at the ends are removed; no empty names.
FullName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


# --- Responses -------------------------------------------------------------------


class UserRead(BaseModel):
    """What the API returns about a user. Only these fields ever leave the server —
    password_hash, failed_login_attempts, locked_until are never exposed."""

    model_config = ConfigDict(from_attributes=True)  # build from a SQLAlchemy User

    id: uuid.UUID
    email: str
    full_name: str
    status: str
    created_at: datetime
    updated_at: datetime
    last_login_at: datetime | None
    email_verified_at: datetime | None
    email_verified: bool  # False → the app asks to confirm the address


# --- Requests --------------------------------------------------------------------


class UserUpdate(BaseModel):
    """PATCH /users/me — only fields a user may change about themselves.

    Email change is not supported yet: it needs email verification (Phase 12).
    """

    model_config = ConfigDict(extra="forbid")

    full_name: FullName | None = None


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=128)
    new_password: NewPassword
