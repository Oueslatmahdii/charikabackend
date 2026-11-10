"""The assistant: RAG (retrieval-augmented generation) over an organization's documents.

    question ─embed─► similar passages (SAME organization, ready documents,
                       similarity ≥ threshold) ─► numbered sources
             ─► LLM with strict rules ─► answer with [n] citations ─► checked

Guarantees enforced in CODE (not left to the model):
* tenant isolation: the organization filter is in the same SQL query as the
  similarity ranking — another organization's passage can't even be read;
* no evidence → "not found" WITHOUT calling the model (fast, nothing invented);
* citations are mapped to real sources; invented numbers are removed;
* a model that says "not found" gets a clean, localized "not found" (no stray sources).
"""

import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.embeddings import EmbeddingProvider
from app.ai.errors import AIUnavailableError
from app.ai.llm import ChatMessage, LLMProvider
from app.ai.prompts import NOT_FOUND_BY_LANGUAGE, Source, build_rag_messages
from app.core.config import settings
from app.core.errors import AssistantUnavailableError
from app.models.document import Document, DocumentChunk, DocumentStatus

logger = logging.getLogger(__name__)

# The model's ways of saying "not in the sources", in our three languages.
_REFUSAL = re.compile(
    r"couldn.?t find|could not find|can.?t find|cannot find|not (?:find|found) (?:this|that|any)|"
    r"no information|n.?ai pas trouvé|ne trouve pas|pas d.?information|aucune information|"
    r"لم أجد|لا تحتوي|لا يوجد",
    re.IGNORECASE,
)
_CITATION = re.compile(r"\[(\d{1,2})\]")
_FRENCH_WORDS = {
    "le", "la", "les", "des", "est", "quel", "quelle", "quels", "quelles", "comment", "pourquoi",
    "combien", "dans", "pour", "une", "du", "sont", "avec", "qui", "que", "quoi", "où", "délai",
}


def detect_language(text_: str) -> str:
    """Good enough to answer "not found" in the user's language: ar / fr / en."""
    if re.search(r"[؀-ۿ]", text_):
        return "ar"
    words = re.findall(r"[a-zàâçéèêëîïôûùüÿœ']+", text_.lower())
    french = sum(w in _FRENCH_WORDS or any(c in w for c in "àâçéèêëîïôûùüÿœ") for w in words)
    return "fr" if french >= max(1, len(words) // 5) else "en"


@dataclass(frozen=True)
class Hit:
    """A retrieved passage."""

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    page_number: int
    page_kind: str  # "page" | "section"
    text: str
    similarity: float

    @property
    def page_label(self) -> str:
        return f"{'section' if self.page_kind == 'section' else 'page'} {self.page_number}"


@dataclass(frozen=True)
class Citation:
    number: int
    document_id: uuid.UUID
    document_title: str
    page_number: int
    page_kind: str
    snippet: str


@dataclass
class Answer:
    text: str
    found: bool  # False = "not found in your documents"
    citations: list[Citation] = field(default_factory=list)
    # True when the answer cites at least one real source. An answer without
    # citations is still shown, but flagged as unverified.
    grounded: bool = False
    model: str | None = None
    seconds: float = 0.0


# --- Retrieval --------------------------------------------------------------------------------


async def search(
    db: AsyncSession,
    organization_id: uuid.UUID,
    query_vector: list[float],
    *,
    limit: int,
    min_similarity: float,
    document_ids: list[uuid.UUID] | None = None,
) -> list[Hit]:
    # pgvector ≥ 0.8: with a filter (our organization), keep scanning the HNSW
    # index until enough matching rows are found, instead of returning too few.
    await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    distance = DocumentChunk.embedding.cosine_distance(query_vector)
    stmt = (
        select(
            DocumentChunk.id,
            DocumentChunk.document_id,
            Document.title,
            DocumentChunk.page_number,
            Document.page_kind,
            DocumentChunk.text,
            (1 - distance).label("similarity"),
        )
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(
            DocumentChunk.organization_id == organization_id,  # tenant isolation
            Document.organization_id == organization_id,
            Document.status == DocumentStatus.READY,
        )
        .order_by(distance)
        .limit(limit)
    )
    if document_ids:
        stmt = stmt.where(DocumentChunk.document_id.in_(document_ids))
    rows = (await db.execute(stmt)).all()
    return [
        Hit(r[0], r[1], r[2], r[3], r[4] or "page", r[5], float(r[6]))
        for r in rows
        if float(r[6]) >= min_similarity
    ]


async def embed_query(embedder: EmbeddingProvider, query: str) -> list[float]:
    try:
        return (await embedder.embed([query]))[0]
    except AIUnavailableError as error:
        logger.warning("Embedding service unavailable: %s", error)
        raise AssistantUnavailableError() from error


# --- Answering ----------------------------------------------------------------------------------


@dataclass
class Prepared:
    """Everything needed to call the model (shared by plain and streamed answers)."""

    language: str
    hits: list[Hit]
    messages: list[ChatMessage]


def _retrieval_query(question: str, history: list[ChatMessage]) -> str:
    """Follow-ups ("and for Nova?") need the previous question to find anything."""
    previous = [m.content for m in history if m.role == "user"][-1:]
    return " ".join([*previous, question])


async def prepare(
    db: AsyncSession,
    organization_id: uuid.UUID,
    question: str,
    *,
    embedder: EmbeddingProvider,
    history: list[ChatMessage] | None = None,
    document_ids: list[uuid.UUID] | None = None,
) -> Prepared:
    history = history or []
    vector = await embed_query(embedder, _retrieval_query(question, history))
    hits = await search(
        db,
        organization_id,
        vector,
        limit=settings.rag_top_k,
        min_similarity=settings.rag_min_similarity,
        document_ids=document_ids,
    )
    sources = [Source(i, h.document_title, h.page_label, h.text) for i, h in enumerate(hits, start=1)]
    return Prepared(detect_language(question), hits, build_rag_messages(question, sources, history))


def not_found(language: str) -> Answer:
    return Answer(text=NOT_FOUND_BY_LANGUAGE.get(language, NOT_FOUND_BY_LANGUAGE["en"]), found=False)


def finalize(raw: str, prepared: Prepared, *, model: str | None = None, seconds: float = 0.0) -> Answer:
    """Turn the model's raw text into a checked Answer."""
    text_ = raw.strip()
    if not text_ or _REFUSAL.search(text_):
        answer = not_found(prepared.language)
        answer.model, answer.seconds = model, seconds
        return answer

    valid = range(1, len(prepared.hits) + 1)
    # Remove citations to sources that don't exist ([7] when there were 5).
    text_ = _CITATION.sub(lambda m: m.group(0) if int(m.group(1)) in valid else "", text_).strip()
    cited: list[int] = []
    for match in _CITATION.finditer(text_):
        number = int(match.group(1))
        if number not in cited:
            cited.append(number)
    citations = [
        Citation(
            number=n,
            document_id=prepared.hits[n - 1].document_id,
            document_title=prepared.hits[n - 1].document_title,
            page_number=prepared.hits[n - 1].page_number,
            page_kind=prepared.hits[n - 1].page_kind,
            snippet=prepared.hits[n - 1].text[:300],
        )
        for n in sorted(cited)
    ]
    return Answer(
        text=text_, found=True, citations=citations, grounded=bool(citations), model=model, seconds=seconds
    )


async def answer_question(
    db: AsyncSession,
    organization_id: uuid.UUID,
    question: str,
    *,
    embedder: EmbeddingProvider,
    llm: LLMProvider,
    history: list[ChatMessage] | None = None,
    document_ids: list[uuid.UUID] | None = None,
) -> Answer:
    started = time.perf_counter()
    prepared = await prepare(
        db, organization_id, question, embedder=embedder, history=history, document_ids=document_ids
    )
    if not prepared.hits:
        return not_found(prepared.language)  # no evidence: don't even ask the model
    try:
        result = await llm.generate(prepared.messages)
    except AIUnavailableError as error:
        logger.warning("Language model unavailable: %s", error)
        raise AssistantUnavailableError() from error
    return finalize(result.text, prepared, model=result.model, seconds=round(time.perf_counter() - started, 2))


async def stream_tokens(llm: LLMProvider, prepared: Prepared) -> AsyncIterator[str]:
    """The model's answer piece by piece (Phase 10 chat). Errors → AssistantUnavailableError."""
    try:
        async for piece in llm.stream(prepared.messages):
            yield piece
    except AIUnavailableError as error:
        logger.warning("Language model unavailable while streaming: %s", error)
        raise AssistantUnavailableError() from error
