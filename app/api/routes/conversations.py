"""Conversations with the assistant: /api/v1/organizations/{organization_id}/conversations

Private: each user only ever sees their own conversations (others → 404).
Requires `documents:read` (every member).

    POST   ""                    new conversation
    GET    ""                    my conversations, most recent first
    GET    /{id}                 one conversation with its messages
    PATCH  /{id}                 rename
    DELETE /{id}                 delete (messages too)
    POST   /{id}/messages        ask → Server-Sent Events stream (or JSON with ?stream=false)
"""

import json
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import StreamingResponse

from app.core.rate_limit import RateLimit
from app.ai.embeddings import EmbeddingProvider, get_embedding_provider
from app.ai.llm import LLMProvider, get_llm_provider
from app.api.deps import CurrentUser, DbSession, OrgPermission
from app.core.errors import AssistantUnavailableError
from app.core.permissions import Permission
from app.db.session import SessionFactory, get_session_factory
from app.schemas.conversation import (
    ConversationCreate,
    ConversationDetail,
    ConversationRead,
    ConversationUpdate,
    MessageCreate,
    MessageRead,
    ReplyRead,
)
from app.schemas.errors import ErrorResponse
from app.schemas.pagination import Page, PaginationParams, pagination_params
from app.services import billing as billing_service
from app.services import conversations as conversation_service

router = APIRouter(
    prefix="/organizations/{organization_id}/conversations",
    tags=["conversations"],
    responses={
        401: {"model": ErrorResponse, "description": "Not authenticated"},
        404: {"model": ErrorResponse, "description": "Organization or conversation not found"},
    },
)

CanUseAssistant = OrgPermission(Permission.DOCUMENTS_READ)
SessionFactoryDep = Annotated[SessionFactory, Depends(get_session_factory)]


@router.post("", response_model=ConversationRead, status_code=status.HTTP_201_CREATED)
async def create_conversation(
    body: ConversationCreate, ctx: CanUseAssistant, user: CurrentUser, db: DbSession
) -> ConversationRead:
    return ConversationRead.model_validate(
        await conversation_service.create(db, ctx, user, title=body.title)
    )


@router.get("", response_model=Page[ConversationRead])
async def list_conversations(
    ctx: CanUseAssistant,
    user: CurrentUser,
    db: DbSession,
    page: Annotated[PaginationParams, Depends(pagination_params)],
) -> Page[ConversationRead]:
    items, total = await conversation_service.list_for_user(db, ctx, user, page)
    return Page(
        items=[ConversationRead.model_validate(c) for c in items],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/{conversation_id}", response_model=ConversationDetail)
async def read_conversation(
    conversation_id: uuid.UUID, ctx: CanUseAssistant, user: CurrentUser, db: DbSession
) -> ConversationDetail:
    conversation = await conversation_service.get(db, ctx, user, conversation_id)
    messages = await conversation_service.messages_of(db, conversation)
    return ConversationDetail(
        **ConversationRead.model_validate(conversation).model_dump(),
        messages=[MessageRead(**conversation_service.message_dict(m)) for m in messages],
    )


@router.patch("/{conversation_id}", response_model=ConversationRead)
async def rename_conversation(
    conversation_id: uuid.UUID,
    body: ConversationUpdate,
    ctx: CanUseAssistant,
    user: CurrentUser,
    db: DbSession,
) -> ConversationRead:
    conversation = await conversation_service.get(db, ctx, user, conversation_id)
    return ConversationRead.model_validate(await conversation_service.rename(db, conversation, body.title))


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: uuid.UUID, ctx: CanUseAssistant, user: CurrentUser, db: DbSession
) -> Response:
    conversation = await conversation_service.get(db, ctx, user, conversation_id)
    await conversation_service.delete(db, conversation)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{conversation_id}/messages",
    dependencies=[RateLimit("question", 30, 60, per="user")],
    responses={
        200: {
            "content": {"text/event-stream": {}, "application/json": {}},
            "description": "Stream of events, or the reply as JSON with ?stream=false",
        },
        503: {"model": ErrorResponse, "description": "AI service unavailable (?stream=false)"},
    },
)
async def send_message(
    conversation_id: uuid.UUID,
    body: MessageCreate,
    ctx: CanUseAssistant,
    user: CurrentUser,
    db: DbSession,
    session_factory: SessionFactoryDep,
    embedder: Annotated[EmbeddingProvider, Depends(get_embedding_provider)],
    llm: Annotated[LLMProvider, Depends(get_llm_provider)],
    stream: Annotated[bool, Query(description="false: wait and return JSON")] = True,
):
    # Checked BEFORE streaming starts, so "not found" is a normal 404 response.
    await conversation_service.get(db, ctx, user, conversation_id)
    await billing_service.use_question(db, ctx.organization.id, user.id)  # plan allowance (402)
    events = conversation_service.stream_reply(
        session_factory,
        organization_id=ctx.organization.id,
        user_id=user.id,
        conversation_id=conversation_id,
        content=body.content,
        embedder=embedder,
        llm=llm,
    )
    if stream:
        return StreamingResponse(
            events,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",  # proxies must not buffer the stream
            },
        )

    question = answer = None
    async for event in events:
        payload = json.loads(event.split("data: ", 1)[1])
        if payload["type"] == "user_message":
            question = payload["message"]
        elif payload["type"] == "done":
            answer = payload["message"]
        elif payload["type"] == "error":
            if payload.get("code") == "assistant_unavailable":
                raise AssistantUnavailableError()
            answer = payload.get("message")
    return ReplyRead(question=MessageRead(**question), answer=MessageRead(**answer))
