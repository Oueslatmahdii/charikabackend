"""Document schemas."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, StringConstraints

from app.models.document import DocumentStatus, FileType

DocumentTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Category = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class Uploader(BaseModel):
    id: uuid.UUID
    full_name: str


class DocumentRead(BaseModel):
    id: uuid.UUID
    title: str
    description: str | None
    category: str | None
    original_filename: str
    file_type: FileType
    size_bytes: int
    sha256: str
    status: DocumentStatus
    # Processing (Phase 7)
    processing_error: str | None  # reason code when status == "failed"
    page_count: int | None
    page_kind: str | None  # "page" (PDF) or "section"
    char_count: int | None
    processed_at: datetime | None
    extracted_metadata: dict[str, Any] | None
    chunk_count: int | None  # passages indexed for the assistant
    embedding_model: str | None
    # None if the uploader's account was deleted.
    uploaded_by: Uploader | None
    created_at: datetime
    updated_at: datetime


class DocumentUpdate(BaseModel):
    """PATCH: only the fields sent change. Send `null` to clear category/description."""

    model_config = ConfigDict(extra="forbid")

    title: DocumentTitle | None = None
    category: Category | None = None
    description: Description | None = None


class CategoryCount(BaseModel):
    name: str
    count: int


class DocumentSort(StrEnum):
    NEWEST = "newest"
    OLDEST = "oldest"
    TITLE = "title"
    LARGEST = "largest"


class DocumentPageRead(BaseModel):
    page_number: int
    text: str
    char_count: int
    ocr: bool  # True: read from a scanned image — may contain recognition errors

