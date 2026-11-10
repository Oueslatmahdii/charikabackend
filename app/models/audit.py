"""Audit log (Phase 14): who did what, when, from where — per organization."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import UUIDPrimaryKeyMixin, utcnow
from app.db.tenancy import TenantMixin


class AuditLog(UUIDPrimaryKeyMixin, TenantMixin, Base):
    """Append-only: rows are never updated; old rows are purged by the
    retention task (RETENTION_AUDIT_DAYS)."""

    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_organization_created", "organization_id", "created_at"),)

    # NULL = the system (webhook, scheduled task) or a since-deleted account.
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(50))  # e.g. "member.role_changed"
    target_type: Mapped[str | None] = mapped_column(String(30))
    target_id: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ip: Mapped[str | None] = mapped_column(String(45))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
