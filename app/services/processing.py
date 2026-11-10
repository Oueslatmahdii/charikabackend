"""Document processing: statuses, extraction, storing pages, retries.

Status machine (Document.status):

    uploaded ──worker──► processing ──► ready      (pages stored)
        ▲                     │
        │                     └──────► failed     (processing_error = reason code)
        └──── "Process again" (user) / sweeper (stuck documents) ────┘

Two kinds of failure:
* the FILE is the problem (password-protected, damaged, scanned without OCR):
  `ExtractionError` → status "failed" immediately, with a reason. No retry.
* anything else (database blip, storage hiccup, worker crash): the Celery task
  retries with growing delays; after the last attempt → "failed"
  (`processing_failed`). The sweeper also re-queues documents left behind.
"""

import asyncio
import logging
import uuid
from datetime import timedelta

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.chunking import chunk_pages
from app.ai.embeddings import EmbeddingProvider
from app.core.config import settings
from app.core.errors import ConflictError, PermissionDeniedError
from app.db.mixins import utcnow
from app.db.tenancy import tenant_select
from app.models.document import Document, DocumentChunk, DocumentPage, DocumentStatus
from app.models.organization import Organization
from app.models.user import User
from app.processing.extractors import ExtractionError, extract
from app.processing.ocr import OcrEngine
from app.schemas.pagination import PaginationParams, paginate
from app.services.documents import can_modify, get_document
from app.services.jobs import JobQueue
from app.services.notifications import notify
from app.services.organizations import OrgContext
from app.services.storage import FileStorage

logger = logging.getLogger(__name__)

# A document "processing" for longer than this was abandoned (worker crash).
STALE_PROCESSING = timedelta(minutes=20)
# A document still "uploaded" after this was never picked up (Redis was down...).
STALE_UPLOADED = timedelta(minutes=2)


FAILURE_REASONS = {
    "encrypted_pdf": "The PDF is password-protected.",
    "damaged_file": "The file is damaged or can't be read.",
    "needs_ocr": "The PDF is a scan and text recognition isn't available.",
    "no_text": "No readable text was found.",
    "too_many_pages": "The document has too many pages.",
    "file_missing": "The stored file is missing.",
    "processing_failed": "Something went wrong while reading it.",
}


class AlreadyProcessingError(ConflictError):
    code = "already_processing"
    message = "This document is being processed right now."


# --- Worker side -------------------------------------------------------------------------


async def process_document(
    db: AsyncSession,
    storage: FileStorage,
    document_id: uuid.UUID,
    *,
    ocr: OcrEngine | None,
    embedder: EmbeddingProvider,
) -> str:
    """Process one document. Returns the outcome ("ready", "failed", or why it was skipped).

    Unexpected exceptions propagate: the Celery task retries them.
    """
    now = utcnow()
    document = await db.scalar(
        select(Document).where(Document.id == document_id).with_for_update(skip_locked=True)
    )
    if document is None:
        return "missing_or_locked"  # deleted, or another worker holds it right now
    organization = await db.get(Organization, document.organization_id)
    if organization is None or organization.is_deleted:
        return "organization_deleted"
    if (
        document.status == DocumentStatus.PROCESSING
        and document.processing_started_at is not None
        and now - document.processing_started_at < STALE_PROCESSING
    ):
        return "already_processing"  # duplicate message: someone else is on it

    document.status = DocumentStatus.PROCESSING
    document.processing_attempts += 1
    document.processing_started_at = now
    document.processing_error = None
    await db.commit()  # visible right away: the UI shows "Processing"

    if not await storage.exists(document.storage_key):
        return await _fail(db, document, "file_missing")
    data = b"".join([chunk async for chunk in storage.open(document.storage_key)])

    try:
        # CPU-heavy, blocking work: run it in a thread so the event loop stays free.
        extraction = await asyncio.to_thread(
            extract,
            data,
            document.file_type,
            max_pages=settings.processing_max_pages,
            ocr=ocr,
            ocr_max_pages=settings.ocr_max_pages,
        )
    except ExtractionError as error:
        logger.info(
            "Document can't be processed: %s",
            error.code,
            extra={"document_id": str(document.id)},
        )
        return await _fail(db, document, error.code)

    # Search index (Phase 9): passages + embeddings. If the AI service is down,
    # AIUnavailableError propagates and the task retries later.
    chunks = chunk_pages([(p.number, p.text) for p in extraction.pages if p.text])
    vectors = await embedder.embed([c.text for c in chunks]) if chunks else []

    # Replace any previous extraction (re-processing) in the same transaction.
    await db.execute(delete(DocumentPage).where(DocumentPage.document_id == document.id))
    await db.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document.id))
    db.add_all(
        DocumentPage(
            organization_id=document.organization_id,
            document_id=document.id,
            page_number=page.number,
            text=page.text,
            char_count=len(page.text),
            ocr=page.ocr,
        )
        for page in extraction.pages
    )
    db.add_all(
        DocumentChunk(
            organization_id=document.organization_id,
            document_id=document.id,
            page_number=chunk.page_number,
            chunk_index=chunk.index,
            text=chunk.text,
            embedding=vector,
        )
        for chunk, vector in zip(chunks, vectors, strict=True)
    )
    document.chunk_count = len(chunks)
    document.embedding_model = embedder.model
    document.status = DocumentStatus.READY
    document.page_count = len(extraction.pages)
    document.char_count = extraction.char_count
    document.page_kind = extraction.page_kind
    document.extracted_metadata = extraction.metadata or None
    document.processed_at = utcnow()
    if document.uploaded_by_id:
        notify(
            db,
            user_id=document.uploaded_by_id,
            organization_id=document.organization_id,
            kind="document_ready",
            title=f"“{document.title}” is ready",
            body=f"{len(extraction.pages)} {extraction.page_kind}(s) — you can ask the assistant about it.",
            link=_document_link(document),
        )
    await db.commit()
    logger.info(
        "Document processed",
        extra={
            "document_id": str(document.id),
            "pages": len(extraction.pages),
            "chars": extraction.char_count,
        },
    )
    return "ready"


def _document_link(document: Document) -> str:
    return f"/organizations/{document.organization_id}/documents/{document.id}"


async def _fail(db: AsyncSession, document: Document, code: str) -> str:
    document.status = DocumentStatus.FAILED
    document.processing_error = code
    if document.uploaded_by_id:
        notify(
            db,
            user_id=document.uploaded_by_id,
            organization_id=document.organization_id,
            kind="document_failed",
            title=f"“{document.title}” couldn't be processed",
            body=FAILURE_REASONS.get(code, FAILURE_REASONS["processing_failed"]),
            link=_document_link(document),
        )
    await db.commit()
    return "failed"


async def mark_failed(db: AsyncSession, document_id: uuid.UUID, code: str) -> None:
    """Used by the task when all automatic retries are used up."""
    document = await db.get(Document, document_id)
    if document is not None and document.status != DocumentStatus.READY:
        await _fail(db, document, code)


async def find_stuck_documents(db: AsyncSession, *, limit: int = 100) -> list[uuid.UUID]:
    """Documents that should be (re)queued: never picked up, or abandoned mid-way."""
    now = utcnow()
    rows = await db.scalars(
        select(Document.id)
        .join(Organization, Organization.id == Document.organization_id)
        .where(
            Organization.deleted_at.is_(None),
            Document.processing_attempts <= settings.processing_max_retries,
            or_(
                and_(
                    Document.status == DocumentStatus.UPLOADED,
                    Document.updated_at < now - STALE_UPLOADED,
                ),
                and_(
                    Document.status == DocumentStatus.PROCESSING,
                    Document.processing_started_at < now - STALE_PROCESSING,
                ),
            ),
        )
        .order_by(Document.updated_at)
        .limit(limit)
    )
    return list(rows.all())


async def fail_abandoned_documents(db: AsyncSession) -> int:
    """Stuck in "processing" AND out of retries: give up with a clear status
    instead of showing "Processing…" forever."""
    now = utcnow()
    abandoned = (
        await db.scalars(
            select(Document).where(
                Document.status == DocumentStatus.PROCESSING,
                Document.processing_started_at < now - STALE_PROCESSING,
                Document.processing_attempts > settings.processing_max_retries,
            )
        )
    ).all()
    for document in abandoned:
        document.status = DocumentStatus.FAILED
        document.processing_error = "processing_failed"
    await db.commit()
    return len(abandoned)


# --- API side --------------------------------------------------------------------------


async def request_processing(
    db: AsyncSession,
    jobs: JobQueue,
    ctx: OrgContext,
    user: User,
    document_id: uuid.UUID,
) -> Document:
    """"Process again" button: failed (or finished) documents get a new attempt."""
    document, _ = await get_document(db, ctx, document_id, lock=True)
    if not can_modify(ctx, document, user):
        raise PermissionDeniedError("Only the uploader, admins and owners can do this.")
    if (
        document.status == DocumentStatus.PROCESSING
        and document.processing_started_at is not None
        and utcnow() - document.processing_started_at < STALE_PROCESSING
    ):
        raise AlreadyProcessingError()

    document.status = DocumentStatus.UPLOADED
    document.processing_error = None
    document.processing_attempts = 0  # a fresh start, with fresh automatic retries
    await db.commit()
    await jobs.enqueue_document(document.id)
    return document


async def list_pages(
    db: AsyncSession, ctx: OrgContext, document_id: uuid.UUID, page: PaginationParams
) -> tuple[list[DocumentPage], int]:
    """Extracted text, page by page (the "View text" panel). Tenant-scoped."""
    await get_document(db, ctx, document_id)  # 404 if not in this organization
    stmt = (
        tenant_select(DocumentPage, ctx.organization.id)
        .where(DocumentPage.document_id == document_id)
        .order_by(DocumentPage.page_number)
    )
    return await paginate(db, stmt, page)


async def send_failure_email(db: AsyncSession, sender, document_id: uuid.UUID) -> None:
    """Email the uploader when their document failed (called by the worker)."""
    from app.services import email_templates
    from app.services.email import EmailMessage

    document = await db.get(Document, document_id)
    if document is None or document.status != DocumentStatus.FAILED or not document.uploaded_by_id:
        return
    uploader = await db.get(User, document.uploaded_by_id)
    if uploader is None or not uploader.is_active:
        return
    email = email_templates.document_failed(
        uploader.full_name,
        document.title,
        FAILURE_REASONS.get(document.processing_error or "", FAILURE_REASONS["processing_failed"]),
        f"{settings.frontend_url}{_document_link(document)}",
    )
    await sender.send(
        EmailMessage(to=uploader.email, subject=email.subject, body=email.text, html=email.html, category="document_failed")
    )

