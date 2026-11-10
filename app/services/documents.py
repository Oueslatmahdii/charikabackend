"""Document business logic: upload, list/search, read, update, delete, download.

Who may do what (permissions in app/core/permissions.py):
* every member: list, read, download (documents:read) and upload (documents:upload);
* the UPLOADER may edit/delete their own documents;
* owners and admins may edit/delete ANY document (documents:manage).

Order of operations keeps the database and the file storage consistent:
* upload: store the file FIRST, then insert the row; if the insert fails,
  the file is removed again → no row ever points to a missing file.
* delete: remove the row FIRST, then the file; if the file removal fails we
  only leave an orphan file (logged; a cleanup job can remove it later),
  never a row pointing to nothing.
"""

import asyncio
import logging
import re
import uuid
from collections.abc import AsyncIterator
from pathlib import PurePath
from typing import Any, BinaryIO

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import audit
from app.core.config import settings
from app.services import billing
from app.core.errors import NotFoundError, PermissionDeniedError
from app.core.permissions import Permission
from app.db.tenancy import tenant_select
from app.models.document import Document, DocumentStatus, FileType
from app.models.user import User
from app.schemas.document import DocumentSort
from app.schemas.pagination import PaginationParams, paginate
from app.services.file_validation import validate_upload
from app.services.jobs import JobQueue
from app.services.organizations import OrgContext
from app.services.storage import FileStorage

logger = logging.getLogger(__name__)

_SORTS = {
    DocumentSort.NEWEST: (Document.created_at.desc(), Document.id.desc()),
    DocumentSort.OLDEST: (Document.created_at.asc(), Document.id.asc()),
    DocumentSort.TITLE: (func.lower(Document.title).asc(), Document.id.asc()),
    DocumentSort.LARGEST: (Document.size_bytes.desc(), Document.id.desc()),
}


def _clean(value: str | None) -> str | None:
    """Trim and collapse inner spaces; empty → None."""
    if value is None:
        return None
    value = re.sub(r"\s+", " ", value).strip()
    return value or None


def _with_uploader(stmt: Any) -> Any:
    return stmt.outerjoin(User, User.id == Document.uploaded_by_id)


# --- Upload ----------------------------------------------------------------------------


async def upload(
    db: AsyncSession,
    storage: FileStorage,
    jobs: JobQueue,
    ctx: OrgContext,
    user: User,
    *,
    filename: str | None,
    file: BinaryIO,
    title: str | None = None,
    category: str | None = None,
    description: str | None = None,
) -> tuple[Document, User | None]:
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    # Reading/hashing the file is blocking I/O: do it off the event loop.
    checked = await asyncio.to_thread(validate_upload, filename, file, max_bytes=max_bytes)
    await billing.check_can_upload(db, ctx.organization.id, checked.size_bytes)  # plan limits

    document_id = uuid.uuid7()
    key = f"{ctx.organization.id}/{document_id}"
    await storage.save(key, file)

    document = Document(
        id=document_id,
        organization_id=ctx.organization.id,
        title=(_clean(title) or PurePath(checked.original_filename).stem or "Untitled")[:200],
        category=_clean(category),
        description=_clean(description),
        original_filename=checked.original_filename,
        file_type=checked.file_type,
        content_type=checked.content_type,
        size_bytes=checked.size_bytes,
        sha256=checked.sha256,
        storage_key=key,
        uploaded_by_id=user.id,
    )
    db.add(document)
    audit.record(
        db, ctx.organization.id, actor_id=user.id, action="document.uploaded",
        target=("document", document_id), details={"title": document.title, "size_bytes": checked.size_bytes},
    )
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        await storage.delete(key)  # don't keep a file nobody can reach
        raise

    # Ask a worker to extract the text. If the queue is down the upload still
    # succeeds: the document stays "uploaded" and the sweeper queues it later.
    await jobs.enqueue_document(document_id)

    logger.info(
        "Document uploaded",
        extra={
            "organization_id": str(ctx.organization.id),
            "document_id": str(document_id),
            "size_bytes": checked.size_bytes,
        },
    )
    return document, user


# --- Read ------------------------------------------------------------------------------


async def list_documents(
    db: AsyncSession,
    ctx: OrgContext,
    page: PaginationParams,
    *,
    q: str | None = None,
    category: str | None = None,
    file_type: FileType | None = None,
    status: DocumentStatus | None = None,
    sort: DocumentSort = DocumentSort.NEWEST,
) -> tuple[list[tuple[Document, User | None]], int]:
    stmt = _with_uploader(tenant_select(Document, ctx.organization.id, User))
    if q := _clean(q):
        # Escape LIKE wildcards: searching "50%" must not mean "50 + anything".
        pattern = "%" + re.sub(r"([\\%_])", r"\\\1", q) + "%"
        stmt = stmt.where(
            or_(
                Document.title.ilike(pattern, escape="\\"),
                Document.original_filename.ilike(pattern, escape="\\"),
                Document.description.ilike(pattern, escape="\\"),
            )
        )
    if category := _clean(category):
        stmt = stmt.where(Document.category == category)
    if file_type is not None:
        stmt = stmt.where(Document.file_type == file_type)
    if status is not None:
        stmt = stmt.where(Document.status == status)
    rows, total = await paginate(db, stmt.order_by(*_SORTS[sort]), page)
    return [(d, u) for d, u in rows], total


async def categories(db: AsyncSession, ctx: OrgContext) -> list[tuple[str, int]]:
    rows = await db.execute(
        select(Document.category, func.count())
        .where(Document.organization_id == ctx.organization.id, Document.category.is_not(None))
        .group_by(Document.category)
        .order_by(func.lower(Document.category))
    )
    return [(name, count) for name, count in rows.all()]


async def get_document(
    db: AsyncSession, ctx: OrgContext, document_id: uuid.UUID, *, lock: bool = False
) -> tuple[Document, User | None]:
    # tenant_select: another organization's document id is simply "not found".
    stmt = _with_uploader(
        tenant_select(Document, ctx.organization.id, User).where(Document.id == document_id)
    )
    if lock:
        stmt = stmt.with_for_update(of=Document)
    row = (await db.execute(stmt)).first()
    if row is None:
        raise NotFoundError("Document not found.")
    return row[0], row[1]


def can_modify(ctx: OrgContext, document: Document, user: User) -> bool:
    if ctx.can(Permission.DOCUMENTS_MANAGE):
        return True
    return document.uploaded_by_id == user.id and ctx.can(Permission.DOCUMENTS_UPLOAD)


# --- Update / delete -------------------------------------------------------------------


async def update_document(
    db: AsyncSession,
    ctx: OrgContext,
    user: User,
    document_id: uuid.UUID,
    changes: dict[str, Any],
) -> tuple[Document, User | None]:
    document, uploader = await get_document(db, ctx, document_id, lock=True)
    if not can_modify(ctx, document, user):
        raise PermissionDeniedError("Only the uploader, admins and owners can edit this document.")

    if "title" in changes and changes["title"] is not None:
        document.title = changes["title"]
    for field in ("category", "description"):
        if field in changes:  # explicit null clears the field
            setattr(document, field, _clean(changes[field]))
    await db.commit()
    return document, uploader


async def delete_document(
    db: AsyncSession, storage: FileStorage, ctx: OrgContext, user: User, document_id: uuid.UUID
) -> None:
    document, _ = await get_document(db, ctx, document_id, lock=True)
    if not can_modify(ctx, document, user):
        raise PermissionDeniedError("Only the uploader, admins and owners can delete this document.")

    key = document.storage_key
    await db.delete(document)
    audit.record(
        db, ctx.organization.id, actor_id=user.id, action="document.deleted",
        target=("document", document.id), details={"title": document.title},
    )
    await db.commit()
    try:
        await storage.delete(key)
    except OSError:
        logger.exception("Document row deleted but file removal failed", extra={"storage_key": key})
    logger.info(
        "Document deleted",
        extra={"organization_id": str(ctx.organization.id), "document_id": str(document_id)},
    )


# --- Download --------------------------------------------------------------------------


async def open_for_download(
    db: AsyncSession, storage: FileStorage, ctx: OrgContext, document_id: uuid.UUID
) -> tuple[Document, AsyncIterator[bytes]]:
    document, _ = await get_document(db, ctx, document_id)
    if not await storage.exists(document.storage_key):
        logger.error("Stored file is missing", extra={"storage_key": document.storage_key})
        raise NotFoundError("The file for this document is missing.")
    return document, storage.open(document.storage_key)
