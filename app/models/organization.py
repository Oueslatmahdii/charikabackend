"""Organizations (tenants) and memberships.

A user belongs to an organization through a MEMBERSHIP, and the membership
carries the role. There is no `owner_id` column on the organization: an
organization can have several owners, ownership can be transferred, and all
permission checks look at one place (the membership).

    users ──< memberships >── organizations
              (role, status)
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class MembershipRole(StrEnum):
    OWNER = "owner"        # full control, including deleting the organization
    ADMIN = "admin"        # manages the organization and its members
    EMPLOYEE = "employee"  # uses the organization's features


class MembershipStatus(StrEnum):
    ACTIVE = "active"        # normal member
    SUSPENDED = "suspended"  # access blocked by an owner/admin; history is kept


class Organization(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "organizations"
    __table_args__ = (CheckConstraint("length(btrim(name)) > 0", name="name_not_blank"),)

    # Not unique: two different companies may have the same name.
    name: Mapped[str] = mapped_column(String(100))
    # Soft delete: the row stays (documents, billing and audit history will
    # reference it), but a deleted organization is invisible through the API.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    def __repr__(self) -> str:
        return f"<Organization id={self.id} name={self.name!r}>"


class Membership(UUIDPrimaryKeyMixin, TimestampMixin, TenantMixin, Base):
    """One row per (user, organization) pair."""

    __tablename__ = "memberships"
    __table_args__ = (
        # A user is a member of an organization at most once. Leading column
        # user_id: this index also serves "my organizations" lookups.
        UniqueConstraint("user_id", "organization_id", name="uq_memberships_user_organization"),
        CheckConstraint("role IN ('owner', 'admin', 'employee')", name="role_valid"),
        CheckConstraint("status IN ('active', 'suspended')", name="status_valid"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(
        String(20), default=MembershipStatus.ACTIVE, server_default=MembershipStatus.ACTIVE
    )

    @property
    def is_active(self) -> bool:
        return self.status == MembershipStatus.ACTIVE

    def __repr__(self) -> str:
        return (
            f"<Membership user={self.user_id} org={self.organization_id} "
            f"role={self.role} status={self.status}>"
        )
