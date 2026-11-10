"""Assistant (RAG) schemas."""

import uuid
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Question
    # Optional: only search these documents ("ask about this contract").
    document_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)


class CitationRead(BaseModel):
    number: int  # the [n] used in the answer text
    document_id: uuid.UUID
    document_title: str
    page_number: int
    page_kind: str  # "page" | "section"
    snippet: str  # the passage the answer is based on (start of it)


class AnswerRead(BaseModel):
    answer: str
    found: bool  # False: the documents don't contain the answer
    grounded: bool  # True: the answer cites at least one real source
    citations: list[CitationRead]
    model: str | None
    seconds: float


class SearchHitRead(BaseModel):
    document_id: uuid.UUID
    document_title: str
    page_number: int
    page_kind: str
    text: str
    similarity: float  # 0..1, higher = closer in meaning
