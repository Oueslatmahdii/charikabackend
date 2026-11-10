"""In-app notifications (the bell). A notification belongs to ONE user.

`notify()` only ADDS the row: the caller commits it together with the change
it describes (no notification for something that was rolled back).
"""

import uuid

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.db.mixins import utcnow
from app.models.notification import Notification
from app.schemas.pagination import PaginationParams, paginate


def notify(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    kind: str,
    title: str,
    body: str | None = None,
    link: str | None = None,
    organization_id: uuid.UUID | None = None,
) -> Notification:
    notification = Notification(
        user_id=user_id,
        organization_id=organization_id,
        kind=kind,
        title=title[:200],
        body=body[:500] if body else None,
        link=link,
    )
    db.add(notification)
    return notification


async def list_for_user(
    db: AsyncSession, user_id: uuid.UUID, page: PaginationParams, *, unread_only: bool = False
) -> tuple[list[Notification], int, int]:
    stmt = select(Notification).where(Notification.user_id == user_id)
    if unread_only:
        stmt = stmt.where(Notification.read_at.is_(None))
    items, total = await paginate(db, stmt.order_by(Notification.created_at.desc(), Notification.id.desc()), page)
    unread = await db.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.user_id == user_id, Notification.read_at.is_(None)
        )
    )
    return items, total, unread or 0


async def mark_read(db: AsyncSession, user_id: uuid.UUID, notification_id: uuid.UUID) -> None:
    notification = await db.scalar(
        select(Notification).where(Notification.id == notification_id, Notification.user_id == user_id)
    )
    if notification is None:
        raise NotFoundError("Notification not found.")
    notification.read_at = notification.read_at or utcnow()
    await db.commit()


async def mark_all_read(db: AsyncSession, user_id: uuid.UUID) -> None:
    await db.execute(
        update(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
        .values(read_at=utcnow())
    )
    await db.commit()
