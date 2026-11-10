"""Assistant (RAG): /api/v1/organizations/{organization_id}/...

    POST /assistant/ask   question → answer with [n] citations (documents:read)
    GET  /search?q=       semantic search: passages closest in MEANING (documents:read)

Every member can use them; only the organization's own, processed documents
are searched. 503 `assistant_unavailable` when the AI service is down.
"""

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.core.rate_limit import RateLimit
from app.ai.embeddings import EmbeddingProvider, get_embedding_provider
from app.ai.llm import LLMProvider, get_llm_provider
from app.api.deps import CurrentUser, DbSession, OrgPermission
from app.core.config import settings
from app.core.permissions import Permission
from app.schemas.assistant import AnswerRead, AskRequest, CitationRead, SearchHitRead
from app.schemas.errors import ErrorResponse
from app.services import assistant as assistant_service
from app.services import billing as billing_service

router = APIRouter(
    prefix="/organizations/{organization_id}",
    tags=["assistant"],
    responses={
        401: {"model": ErrorResponse, "description": "Not authenticated"},
        404: {"model": ErrorResponse, "description": "Organization not found"},
        503: {"model": ErrorResponse, "description": "AI service unavailable"},
    },
)

CanRead = OrgPermission(Permission.DOCUMENTS_READ)
EmbedderDep = Annotated[EmbeddingProvider, Depends(get_embedding_provider)]
LLMDep = Annotated[LLMProvider, Depends(get_llm_provider)]


@router.post("/assistant/ask", response_model=AnswerRead, dependencies=[RateLimit("question", 30, 60, per="user")])
async def ask(
    body: AskRequest, ctx: CanRead, user: CurrentUser, db: DbSession, embedder: EmbedderDep, llm: LLMDep
) -> AnswerRead:
    """Answer a question from the organization's documents, with citations."""
    await billing_service.use_question(db, ctx.organization.id, user.id)  # plan allowance (402)
    answer = await assistant_service.answer_question(
        db,
        ctx.organization.id,
        body.question,
        embedder=embedder,
        llm=llm,
        document_ids=body.document_ids,
    )
    return AnswerRead(
        answer=answer.text,
        found=answer.found,
        grounded=answer.grounded,
        citations=[CitationRead(**asdict(c)) for c in answer.citations],
        model=answer.model,
        seconds=answer.seconds,
    )


@router.get("/search", response_model=list[SearchHitRead])
async def semantic_search(
    ctx: CanRead,
    db: DbSession,
    embedder: EmbedderDep,
    q: Annotated[str, Query(min_length=1, max_length=500, description="What you are looking for")],
    limit: Annotated[int, Query(ge=1, le=20)] = 8,
) -> list[SearchHitRead]:
    """Passages closest in meaning to `q` (works across languages)."""
    vector = await assistant_service.embed_query(embedder, q)
    hits = await assistant_service.search(
        db, ctx.organization.id, vector, limit=limit, min_similarity=settings.rag_min_similarity
    )
    return [
        SearchHitRead(
            document_id=h.document_id,
            document_title=h.document_title,
            page_number=h.page_number,
            page_kind=h.page_kind,
            text=h.text,
            similarity=round(h.similarity, 4),
        )
        for h in hits
    ]
