"""Conversations with the assistant (Phase 10).

A conversation belongs to ONE user inside ONE organization (tenant-owned):
it is private — other members, even owners, can't read it. Messages keep
the citations of each answer so the history stays verifiable.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin, utcnow
from app.db.tenancy import TenantMixin


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class MessageStatus(StrEnum):
    COMPLETE = "complete"
    STREAMING = "streaming"  # the answer is being written right now
    INTERRUPTED = "interrupted"  # the user left before the end (partial text kept)
    ERROR = "error"  # the AI service failed


class Conversation(UUIDPrimaryKeyMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "conversations"
    __table_args__ = (
        # "My conversations in this organization, most recent first".
        Index("ix_conversations_owner_recent", "organization_id", "user_id", "updated_at"),
        CheckConstraint("length(btrim(title)) > 0", name="title_not_blank"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(120))


class Message(UUIDPrimaryKeyMixin, TenantMixin, Base):
    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_conversation_created", "conversation_id", "created_at"),
        CheckConstraint("role IN ('user', 'assistant')", name="role_valid"),
        CheckConstraint(
            "status IN ('complete', 'streaming', 'interrupted', 'error')", name="status_valid"
        ),
    )

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(20), default=MessageStatus.COMPLETE, server_default=MessageStatus.COMPLETE
    )
    # Assistant answers: [{number, document_id, document_title, page_number, page_kind, snippet}]
    citations: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    found: Mapped[bool | None] = mapped_column(Boolean)
    grounded: Mapped[bool | None] = mapped_column(Boolean)
    model: Mapped[str | None] = mapped_column(String(100))
    error_code: Mapped[str | None] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
