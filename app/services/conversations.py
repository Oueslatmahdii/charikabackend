"""Conversations with the assistant: CRUD + sending a message (streamed answer).

Privacy rule: a conversation is visible ONLY to the user who created it, in
the organization it was created in. Anyone else (including owners/admins)
gets 404 — same answer as for a conversation that doesn't exist.

Streaming protocol (Server-Sent Events, one JSON object per event):

    event: message  data: {"type": "user_message", "message": {...}}      saved question
    event: message  data: {"type": "sources", "count": 3}                 passages found
    event: message  data: {"type": "token", "text": "Le délai"}           ... many times
    event: message  data: {"type": "done", "message": {...}}              final, checked answer
    event: message  data: {"type": "error", "code": "assistant_unavailable", "message": {...}}
"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import asdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.embeddings import EmbeddingProvider
from app.ai.llm import ChatMessage, LLMProvider
from app.core.errors import AssistantUnavailableError, NotFoundError
from app.db.mixins import utcnow
from app.db.session import SessionFactory
from app.db.tenancy import tenant_select
from app.models.conversation import Conversation, Message, MessageRole, MessageStatus
from app.models.user import User
from app.schemas.pagination import PaginationParams, paginate
from app.services import assistant
from app.services.organizations import OrgContext

logger = logging.getLogger(__name__)

TITLE_MAX = 60
HISTORY_MESSAGES = 6


def _owned(ctx: OrgContext, user: User):
    return tenant_select(Conversation, ctx.organization.id).where(Conversation.user_id == user.id)


async def create(db: AsyncSession, ctx: OrgContext, user: User, *, title: str | None) -> Conversation:
    conversation = Conversation(
        organization_id=ctx.organization.id, user_id=user.id, title=title or "New conversation"
    )
    db.add(conversation)
    await db.commit()
    return conversation


async def list_for_user(
    db: AsyncSession, ctx: OrgContext, user: User, page: PaginationParams
) -> tuple[list[Conversation], int]:
    stmt = _owned(ctx, user).order_by(Conversation.updated_at.desc(), Conversation.id.desc())
    return await paginate(db, stmt, page)


async def get(db: AsyncSession, ctx: OrgContext, user: User, conversation_id: uuid.UUID) -> Conversation:
    conversation = await db.scalar(_owned(ctx, user).where(Conversation.id == conversation_id))
    if conversation is None:
        raise NotFoundError("Conversation not found.")
    return conversation


async def messages_of(db: AsyncSession, conversation: Conversation) -> list[Message]:
    rows = await db.scalars(
        tenant_select(Message, conversation.organization_id)
        .where(Message.conversation_id == conversation.id)
        .order_by(Message.created_at, Message.id)
    )
    return list(rows.all())


async def rename(db: AsyncSession, conversation: Conversation, title: str) -> Conversation:
    conversation.title = title
    await db.commit()
    return conversation


async def delete(db: AsyncSession, conversation: Conversation) -> None:
    await db.delete(conversation)  # messages cascade
    await db.commit()


# --- Sending a message -----------------------------------------------------------------------


def message_dict(message: Message) -> dict[str, Any]:
    return {
        "id": str(message.id),
        "role": message.role,
        "content": message.content,
        "status": message.status,
        "citations": message.citations or [],
        "found": message.found,
        "grounded": message.grounded,
        "model": message.model,
        "error_code": message.error_code,
        "created_at": message.created_at.isoformat(),
    }


def _event(payload: dict[str, Any]) -> str:
    return f"event: message\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _history(messages: list[Message]) -> list[ChatMessage]:
    usable = [m for m in messages if m.status == MessageStatus.COMPLETE and m.content]
    return [ChatMessage(m.role, m.content) for m in usable[-HISTORY_MESSAGES:]]


async def stream_reply(
    session_factory: SessionFactory,
    *,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    content: str,
    embedder: EmbeddingProvider,
    llm: LLMProvider,
) -> AsyncIterator[str]:
    """Save the question, stream the answer, save the answer. Never raises:
    failures become an `error` event + a message with status "error"."""
    async with session_factory() as db:
        conversation = await db.get(Conversation, conversation_id)
        if conversation is None or conversation.user_id != user_id:
            yield _event({"type": "error", "code": "not_found"})
            return
        previous = await messages_of(db, conversation)

        question = Message(
            organization_id=organization_id,
            conversation_id=conversation_id,
            role=MessageRole.USER,
            content=content,
        )
        db.add(question)
        if not previous and conversation.title == "New conversation":
            conversation.title = content if len(content) <= TITLE_MAX else content[: TITLE_MAX - 1] + "…"
        conversation.updated_at = utcnow()
        reply = Message(
            organization_id=organization_id,
            conversation_id=conversation_id,
            role=MessageRole.ASSISTANT,
            content="",
            status=MessageStatus.STREAMING,
            model=llm.model,
        )
        db.add(reply)
        await db.commit()
        yield _event({"type": "user_message", "message": message_dict(question)})

        started = time.perf_counter()
        parts: list[str] = []
        try:
            prepared = await assistant.prepare(
                db, organization_id, content, embedder=embedder, history=_history(previous)
            )
            yield _event({"type": "sources", "count": len(prepared.hits)})
            if not prepared.hits:
                answer = assistant.not_found(prepared.language)
            else:
                async for piece in assistant.stream_tokens(llm, prepared):
                    parts.append(piece)
                    yield _event({"type": "token", "text": piece})
                answer = assistant.finalize(
                    "".join(parts), prepared, model=llm.model, seconds=round(time.perf_counter() - started, 2)
                )
            reply.content = answer.text
            reply.status = MessageStatus.COMPLETE
            reply.found = answer.found
            reply.grounded = answer.grounded
            reply.citations = [
                {**asdict(c), "document_id": str(c.document_id)} for c in answer.citations
            ]
            await db.commit()
            yield _event({"type": "done", "message": message_dict(reply)})
        except AssistantUnavailableError:
            reply.content = "".join(parts)
            reply.status = MessageStatus.ERROR
            reply.error_code = "assistant_unavailable"
            await db.commit()
            yield _event({"type": "error", "code": "assistant_unavailable", "message": message_dict(reply)})
        except (asyncio.CancelledError, GeneratorExit):
            # The user closed the page / stopped the request: keep what was written.
            reply.content = "".join(parts)
            reply.status = MessageStatus.INTERRUPTED
            await asyncio.shield(db.commit())
            logger.info("Answer interrupted by the client", extra={"conversation_id": str(conversation_id)})
            raise
        except Exception:
            logger.exception("Unexpected error while answering")
            reply.content = "".join(parts)
            reply.status = MessageStatus.ERROR
            reply.error_code = "internal_error"
            await db.commit()
            yield _event({"type": "error", "code": "internal_error", "message": message_dict(reply)})
