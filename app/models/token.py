"""Server-side tokens: refresh tokens (sessions) and password-reset tokens.

Only a SHA-256 hash of each token is stored. The raw token exists only in the
response to the client (or in the email). If the database leaks, the stored
hashes cannot be used to log in or reset a password.

SHA-256 (fast) is fine here — unlike passwords — because these tokens are
long random values (256 bits) that cannot be guessed or brute-forced.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import UUIDPrimaryKeyMixin, utcnow


class RevokeReason(StrEnum):
    ROTATED = "rotated"                  # exchanged for a new token via /auth/refresh
    LOGOUT = "logout"
    PASSWORD_CHANGE = "password_change"
    PASSWORD_RESET = "password_reset"
    REUSE_DETECTED = "reuse_detected"    # theft suspected → all sessions ended


class RefreshToken(UUIDPrimaryKeyMixin, Base):
    """One row per logged-in session (device/browser)."""

    __tablename__ = "refresh_tokens"
    __table_args__ = (
        CheckConstraint(
            "revoked_reason IS NULL OR revoked_reason IN "
            "('rotated', 'logout', 'password_change', 'password_reset', 'reuse_detected')",
            name="revoked_reason_valid",
        ),
        # Both set or both empty.
        CheckConstraint(
            "(revoked_at IS NULL) = (revoked_reason IS NULL)", name="revoked_fields_consistent"
        ),
    )

    # ondelete=CASCADE: deleting a user deletes their sessions automatically.
    # index=True: we often look up "all tokens of this user" (logout everywhere).
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Set on logout / rotation / password change: the token stops working at once.
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # WHY it was revoked. Only reuse of a *rotated* token signals theft; reuse of
    # a token ended by logout/password change is just a device not yet informed.
    revoked_reason: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class PasswordResetToken(UUIDPrimaryKeyMixin, Base):
    """A one-time, short-lived password-reset link."""

    __tablename__ = "password_reset_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Set when the link is used (or replaced by a newer one): it works only once.
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
