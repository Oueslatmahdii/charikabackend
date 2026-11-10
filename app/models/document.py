"""Documents uploaded to an organization.

The FILE lives in file storage (local folder now, S3 later) under
`storage_key`; this table holds its METADATA. Tenant-owned: every query goes
through `tenant_select(Document, organization_id)`.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from pgvector.sqlalchemy import Vector
from sqlalchemy.orm import Mapped, mapped_column

from app.core.config import settings
from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class DocumentStatus(StrEnum):
    UPLOADED = "uploaded"      # stored, not processed yet
    PROCESSING = "processing"  # text extraction / indexing running (Phase 7)
    READY = "ready"            # searchable by the assistant (Phases 7–9)
    FAILED = "failed"          # processing failed; can be retried (Phase 7)


class FileType(StrEnum):
    PDF = "pdf"
    DOCX = "docx"
    TXT = "txt"
    MD = "md"


class Document(UUIDPrimaryKeyMixin, TimestampMixin, TenantMixin, Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "status IN ('uploaded', 'processing', 'ready', 'failed')", name="status_valid"
        ),
        CheckConstraint("file_type IN ('pdf', 'docx', 'txt', 'md')", name="file_type_valid"),
        CheckConstraint("size_bytes > 0", name="size_positive"),
        CheckConstraint("page_kind IS NULL OR page_kind IN ('page', 'section')", name="page_kind_valid"),
        CheckConstraint("length(btrim(title)) > 0", name="title_not_blank"),
        # The list page: one organization's documents, newest first.
        Index("ix_documents_organization_created", "organization_id", "created_at"),
        # The worker's sweeper looks for documents stuck in "uploaded"/"processing".
        Index("ix_documents_status_updated", "status", "updated_at"),
    )

    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    # Free-form grouping ("Contracts", "HR"...), see list filters.
    category: Mapped[str | None] = mapped_column(String(50))

    # About the file. `original_filename` is only ever DISPLAYED (and used as
    # the download name) — never used to build a path.
    original_filename: Mapped[str] = mapped_column(String(255))
    file_type: Mapped[str] = mapped_column(String(10))
    content_type: Mapped[str] = mapped_column(String(100))  # decided by us, not the browser
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))  # integrity check / duplicate detection
    storage_key: Mapped[str] = mapped_column(String(100), unique=True)

    status: Mapped[str] = mapped_column(
        String(20), default=DocumentStatus.UPLOADED, server_default=DocumentStatus.UPLOADED
    )
    # --- Processing (Phase 7) ---
    # Why processing failed, as a stable code ("encrypted_pdf", "needs_ocr", ...).
    processing_error: Mapped[str | None] = mapped_column(String(50))
    processing_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    processing_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    page_count: Mapped[int | None] = mapped_column(Integer)
    char_count: Mapped[int | None] = mapped_column(Integer)
    # "page" (PDF) or "section" (DOCX/TXT/MD: no fixed pages)
    page_kind: Mapped[str | None] = mapped_column(String(10))
    # Title/author/creation date found inside the file, OCR page count...
    extracted_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Search index (Phase 9): how many passages were embedded, and with which
    # model (vectors of different models can't be compared: re-embed on change).
    chunk_count: Mapped[int | None] = mapped_column(Integer)
    embedding_model: Mapped[str | None] = mapped_column(String(100))

    # SET NULL: the document belongs to the organization, not to the person;
    # it stays if the uploader's account is deleted.
    uploaded_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )

    def __repr__(self) -> str:
        return f"<Document id={self.id} org={self.organization_id} title={self.title!r}>"


class DocumentPage(UUIDPrimaryKeyMixin, TenantMixin, Base):
    """Extracted text of one page (PDF) or section (DOCX/TXT/MD) of a document.

    Tenant-owned like everything else: `organization_id` is copied from the
    document so every query can (and must) be filtered by organization.
    The AI phases read from here (and will add embeddings in Phase 8).
    """

    __tablename__ = "document_pages"
    __table_args__ = (
        UniqueConstraint("document_id", "page_number", name="uq_document_pages_document_page"),
        CheckConstraint("page_number >= 1", name="page_number_positive"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE")
    )
    page_number: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    char_count: Mapped[int] = mapped_column(Integer)
    # True if the text came from OCR (a scanned page): may contain recognition errors.
    ocr: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class DocumentChunk(UUIDPrimaryKeyMixin, TenantMixin, Base):
    """A passage of a document (~800 characters) with its embedding — what the
    assistant searches. Tenant-owned: searches always filter by organization_id
    in the SAME query as the similarity ranking.
    """

    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index", name="uq_document_chunks_document_index"),
        Index("ix_document_chunks_document_id", "document_id"),
        # HNSW: approximate nearest-neighbour index for fast similarity search
        # (cosine distance, the measure bge-m3 is trained for).
        Index(
            "ix_document_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE")
    )
    page_number: Mapped[int] = mapped_column(Integer)  # for the citation "page 4"
    chunk_index: Mapped[int] = mapped_column(Integer)  # order inside the document
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(settings.embedding_dimensions))

