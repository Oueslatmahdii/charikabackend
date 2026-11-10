"""Documents: /api/v1/organizations/{organization_id}/documents

| Endpoint                     | Permission                                   |
|------------------------------|----------------------------------------------|
| POST   ""  (multipart)       | documents:upload (every member)              |
| GET    ""  (search/filter)   | documents:read (every member)                |
| GET    /categories           | documents:read                               |
| GET    /{id}                 | documents:read                               |
| GET    /{id}/download        | documents:read                               |
| PATCH  /{id}                 | uploader, or documents:manage (owner/admin)  |
| DELETE /{id}                 | uploader, or documents:manage (owner/admin)  |
| GET    /{id}/pages           | documents:read  (extracted text, Phase 7)    |
| POST   /{id}/process         | uploader, or documents:manage (re-process)   |

Uploading queues a background job (Celery) that extracts the text; the
document goes uploaded → processing → ready / failed.
"""

import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse

from app.core.rate_limit import RateLimit
from app.api.deps import CurrentUser, DbSession, OrgPermission
from app.core.config import settings
from app.core.permissions import Permission
from app.models.document import Document, DocumentStatus, FileType
from app.models.user import User
from app.schemas.document import (
    CategoryCount,
    DocumentPageRead,
    DocumentRead,
    DocumentSort,
    DocumentUpdate,
    Uploader,
)
from app.schemas.errors import ErrorResponse
from app.schemas.pagination import Page, PaginationParams, pagination_params
from app.services import documents as document_service
from app.services import processing as processing_service
from app.services.jobs import JobQueue, get_job_queue
from app.services.storage import FileStorage, get_file_storage

router = APIRouter(
    prefix="/organizations/{organization_id}/documents",
    tags=["documents"],
    responses={
        401: {"model": ErrorResponse, "description": "Not authenticated"},
        404: {"model": ErrorResponse, "description": "Organization or document not found"},
    },
)

CanRead = OrgPermission(Permission.DOCUMENTS_READ)
CanUpload = OrgPermission(Permission.DOCUMENTS_UPLOAD)
StorageDep = Annotated[FileStorage, Depends(get_file_storage)]
JobsDep = Annotated[JobQueue, Depends(get_job_queue)]


def document_read(document: Document, uploader: User | None) -> DocumentRead:
    return DocumentRead(
        id=document.id,
        title=document.title,
        description=document.description,
        category=document.category,
        original_filename=document.original_filename,
        file_type=document.file_type,
        size_bytes=document.size_bytes,
        sha256=document.sha256,
        status=document.status,
        processing_error=document.processing_error,
        page_count=document.page_count,
        page_kind=document.page_kind,
        char_count=document.char_count,
        processed_at=document.processed_at,
        extracted_metadata=document.extracted_metadata,
        chunk_count=document.chunk_count,
        embedding_model=document.embedding_model,
        uploaded_by=Uploader(id=uploader.id, full_name=uploader.full_name) if uploader else None,
        created_at=document.created_at,
        updated_at=document.updated_at,
    )


@router.post(
    "",
    dependencies=[RateLimit("upload", 60, 600, per="user")],
    response_model=DocumentRead,
    status_code=status.HTTP_201_CREATED,
    responses={
        413: {"model": ErrorResponse, "description": "File too large"},
        415: {"model": ErrorResponse, "description": "Unsupported file type"},
        422: {"model": ErrorResponse, "description": "Invalid / damaged / empty file"},
    },
)
async def upload_document(
    ctx: CanUpload,
    user: CurrentUser,
    db: DbSession,
    storage: StorageDep,
    jobs: JobsDep,
    file: Annotated[
        UploadFile,
        File(description=f"PDF, DOCX, TXT or MD — max {settings.max_upload_size_mb} MB"),
    ],
    title: Annotated[str | None, Form(max_length=200)] = None,
    category: Annotated[str | None, Form(max_length=50)] = None,
    description: Annotated[str | None, Form(max_length=2000)] = None,
) -> DocumentRead:
    """Upload a document (multipart/form-data). Title defaults to the file name."""
    document, uploader = await document_service.upload(
        db,
        storage,
        jobs,
        ctx,
        user,
        filename=file.filename,
        file=file.file,
        title=title,
        category=category,
        description=description,
    )
    return document_read(document, uploader)


@router.get("", response_model=Page[DocumentRead])
async def list_documents(
    ctx: CanRead,
    db: DbSession,
    page: Annotated[PaginationParams, Depends(pagination_params)],
    q: Annotated[str | None, Query(max_length=100, description="Search title, file name, description")] = None,
    category: Annotated[str | None, Query(max_length=50)] = None,
    file_type: Annotated[FileType | None, Query(alias="type")] = None,
    status_filter: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    sort: DocumentSort = DocumentSort.NEWEST,
) -> Page[DocumentRead]:
    rows, total = await document_service.list_documents(
        db, ctx, page, q=q, category=category, file_type=file_type, status=status_filter, sort=sort
    )
    return Page(
        items=[document_read(d, u) for d, u in rows], total=total, limit=page.limit, offset=page.offset
    )


@router.get("/categories", response_model=list[CategoryCount])
async def list_categories(ctx: CanRead, db: DbSession) -> list[CategoryCount]:
    """Categories in use, with how many documents each has."""
    return [CategoryCount(name=n, count=c) for n, c in await document_service.categories(db, ctx)]


@router.get("/{document_id}", response_model=DocumentRead)
async def read_document(document_id: uuid.UUID, ctx: CanRead, db: DbSession) -> DocumentRead:
    return document_read(*await document_service.get_document(db, ctx, document_id))


@router.get(
    "/{document_id}/download",
    response_class=StreamingResponse,
    responses={200: {"content": {"application/octet-stream": {}}, "description": "The file"}},
)
async def download_document(
    document_id: uuid.UUID, ctx: CanRead, db: DbSession, storage: StorageDep
) -> StreamingResponse:
    document, chunks = await document_service.open_for_download(db, storage, ctx, document_id)
    return StreamingResponse(
        chunks,
        media_type=document.content_type,
        headers={
            "Content-Disposition": _attachment(document.original_filename),
            "Content-Length": str(document.size_bytes),
            # Never let the browser "guess" a type (e.g. treat a text file as HTML)
            # and never cache company documents in shared caches.
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.patch(
    "/{document_id}",
    response_model=DocumentRead,
    responses={403: {"model": ErrorResponse, "description": "Not the uploader, admin or owner"}},
)
async def update_document(
    document_id: uuid.UUID, body: DocumentUpdate, ctx: CanRead, user: CurrentUser, db: DbSession
) -> DocumentRead:
    changes = body.model_dump(include=body.model_fields_set)
    return document_read(
        *await document_service.update_document(db, ctx, user, document_id, changes)
    )


@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={403: {"model": ErrorResponse, "description": "Not the uploader, admin or owner"}},
)
async def delete_document(
    document_id: uuid.UUID, ctx: CanRead, user: CurrentUser, db: DbSession, storage: StorageDep
) -> Response:
    await document_service.delete_document(db, storage, ctx, user, document_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{document_id}/pages", response_model=Page[DocumentPageRead])
async def list_document_pages(
    document_id: uuid.UUID,
    ctx: CanRead,
    db: DbSession,
    page: Annotated[PaginationParams, Depends(pagination_params)],
) -> Page[DocumentPageRead]:
    """Extracted text, page by page (PDF) or section by section (other formats)."""
    pages, total = await processing_service.list_pages(db, ctx, document_id, page)
    return Page(
        items=[
            DocumentPageRead(page_number=p.page_number, text=p.text, char_count=p.char_count, ocr=p.ocr)
            for p in pages
        ],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/{document_id}/process",
    dependencies=[RateLimit("reprocess", 30, 600, per="user")],
    response_model=DocumentRead,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        403: {"model": ErrorResponse, "description": "Not the uploader, admin or owner"},
        409: {"model": ErrorResponse, "description": "Already processing"},
    },
)
async def process_document_again(
    document_id: uuid.UUID, ctx: CanRead, user: CurrentUser, db: DbSession, jobs: JobsDep
) -> DocumentRead:
    """Queue the document for (re)processing — e.g. after a failure. 202: accepted, runs in the background."""
    await processing_service.request_processing(db, jobs, ctx, user, document_id)
    return document_read(*await document_service.get_document(db, ctx, document_id))


def _attachment(filename: str) -> str:
    """Content-Disposition that is safe for any filename (quotes, accents, Arabic...)."""
    ascii_name = "".join(c if c.isascii() and c.isprintable() and c not in '"\\' else "_" for c in filename)
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
