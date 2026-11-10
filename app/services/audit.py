"""Audit log helpers (Phase 14).

    audit.record(db, ctx.organization.id, actor_id=user.id, action="member.removed",
                 target=("membership", membership.id), details={"role": "admin"})

`record` only ADDS the row to the session: it is committed together with the
change it describes (both saved, or neither). Never put secrets or document
contents in `details`.
"""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import client_ip_var
from app.models.audit import AuditLog
from app.models.user import User


def record(
    db: AsyncSession,
    organization_id: uuid.UUID,
    *,
    actor_id: uuid.UUID | None,
    action: str,
    target: tuple[str, Any] | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    db.add(
        AuditLog(
            organization_id=organization_id,
            actor_id=actor_id,
            action=action,
            target_type=target[0] if target else None,
            target_id=str(target[1]) if target else None,
            details=details,
            ip=client_ip_var.get(),
        )
    )


async def list_for_organization(
    db: AsyncSession, organization_id: uuid.UUID, *, limit: int, offset: int, action: str | None = None
) -> tuple[list[tuple[AuditLog, User | None]], int]:
    where = [AuditLog.organization_id == organization_id]
    if action:
        where.append(AuditLog.action.startswith(action))
    total = await db.scalar(select(func.count()).select_from(AuditLog).where(*where))
    rows = (
        await db.execute(
            select(AuditLog, User)
            .outerjoin(User, User.id == AuditLog.actor_id)
            .where(*where)
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return [(log, user) for log, user in rows], total or 0
