"""Audit log schemas (Phase 14)."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel


class AuditActor(BaseModel):
    id: uuid.UUID
    full_name: str
    email: str


class AuditLogRead(BaseModel):
    id: uuid.UUID
    action: str
    actor: AuditActor | None  # None = the system (webhook, scheduled task) or a deleted account
    target_type: str | None
    target_id: str | None
    details: dict[str, Any] | None
    ip: str | None
    created_at: datetime
