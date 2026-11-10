"""Invitations to join an organization.

An invitation is addressed to an EMAIL, not to a user: the person may not
have an account yet. The link in the email carries a random token; only its
SHA-256 hash is stored (same scheme as password-reset tokens).

Lifecycle:

    pending ──accept──► accepted   (a membership is created)
       │ ──decline──► declined
       │ ──revoke───► revoked      (by an owner/admin)
       └ ──(time)───► expired      (recorded when someone tries to use it,
                                    or when a new invitation replaces it)
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class InvitationStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    REVOKED = "revoked"
    EXPIRED = "expired"


class Invitation(UUIDPrimaryKeyMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "invitations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'accepted', 'declined', 'revoked', 'expired')",
            name="status_valid",
        ),
        CheckConstraint("role IN ('owner', 'admin', 'employee')", name="role_valid"),
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        # At most ONE pending invitation per email per organization. A partial
        # unique index: accepted/declined/... rows (history) don't count.
        Index(
            "uq_invitations_pending_email",
            "organization_id",
            "email",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    email: Mapped[str] = mapped_column(String(320))
    role: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(
        String(20), default=InvitationStatus.PENDING, server_default=InvitationStatus.PENDING
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # SET NULL: if the inviter's account is deleted, the invitation stays valid.
    invited_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    # When it was accepted / declined / revoked.
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def __repr__(self) -> str:
        return f"<Invitation org={self.organization_id} email={self.email!r} status={self.status}>"
