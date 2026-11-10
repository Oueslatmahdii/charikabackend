"""Conversation and message schemas."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, StringConstraints

ConversationTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
MessageContent = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: ConversationTitle | None = None


class ConversationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: ConversationTitle


class ConversationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime


class MessageRead(BaseModel):
    id: uuid.UUID
    role: str  # "user" | "assistant"
    content: str
    status: str  # complete | streaming | interrupted | error
    citations: list[dict[str, Any]]
    found: bool | None
    grounded: bool | None
    model: str | None
    error_code: str | None
    created_at: datetime


class ConversationDetail(ConversationRead):
    messages: list[MessageRead]


class MessageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: MessageContent


class ReplyRead(BaseModel):
    """Non-streamed reply (?stream=false): the saved question and answer."""

    question: MessageRead
    answer: MessageRead
