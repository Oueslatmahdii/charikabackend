"""Reusable column sets shared by (almost) every table."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import DateTime, func
from sqlalchemy.orm import Mapped, mapped_column


def utcnow() -> datetime:
    """Current time, timezone-aware, in UTC. Always use this — never naive datetimes."""
    return datetime.now(UTC)


class UUIDPrimaryKeyMixin:
    # UUIDv7: random enough to be unguessable, but ordered by creation time,
    # so new rows go to the end of the index (fast inserts, like an integer id).
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)


class TimestampMixin:
    # `default` / `onupdate`: values are set in Python, so they are available on
    # the object right after commit (no extra database round-trip — with async,
    # reloading an expired attribute would raise an error).
    # `server_default`: the database also fills them if a row is inserted with raw SQL.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )
