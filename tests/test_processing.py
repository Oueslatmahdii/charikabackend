"""Phase 7 — Processing pipeline: statuses, pages, failures, retries, API."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.core.config import settings
from app.db.mixins import utcnow
from app.models import Document, DocumentPage
from app.services import processing
from app.services.storage import LocalFileStorage, get_file_storage
from tests import files
from tests.helpers import ORGS, create_org


@pytest.fixture
def storage(app, tmp_path):
    local = LocalFileStorage(tmp_path / "storage")
    app.dependency_overrides[get_file_storage] = lambda: local
    return local


def docs_url(team, suffix: str = "") -> str:
    return f"{ORGS}/{team.id}/documents{suffix}"


async def upload(client, team, name="contract.pdf", content=None, who="owner") -> dict:
    content = content if content is not None else files.text_pdf(["Atlas pays within 30 days", "Signed in Tunis"])
    response = await client.post(
        docs_url(team), headers=team.headers[who], files={"file": (name, content, "application/octet-stream")}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def process(db_session, storage, doc: dict, ocr=None) -> str:
    return await processing.process_document(
        db_session, storage, uuid.UUID(doc["id"]), ocr=ocr, embedder=files.FakeEmbedder()
    )


# --- Upload queues a job -------------------------------------------------------------------


async def test_upload_queues_processing(client, team, storage, job_queue):
    doc = await upload(client, team)

    assert doc["status"] == "uploaded"
    assert job_queue.documents == [uuid.UUID(doc["id"])]


async def test_upload_still_works_when_the_queue_is_down(client, team, storage, job_queue):
    async def unreachable(document_id):
        return False

    job_queue.enqueue_document = unreachable

    doc = await upload(client, team)

    assert doc["status"] == "uploaded"  # the sweeper will pick it up later


# --- Worker: success -------------------------------------------------------------------------


async def test_processing_extracts_pages(client, team, storage, db_session):
    doc = await upload(client, team)

    outcome = await process(db_session, storage, doc)

    assert outcome == "ready"
    body = (await client.get(docs_url(team, f"/{doc['id']}"), headers=team.headers["employee"])).json()
    assert body["status"] == "ready"
    assert body["page_count"] == 2
    assert body["page_kind"] == "page"
    assert body["char_count"] == len("Atlas pays within 30 days") + len("Signed in Tunis")
    assert body["processing_error"] is None
    assert body["processed_at"] is not None

    pages = (await client.get(docs_url(team, f"/{doc['id']}/pages"), headers=team.headers["employee"])).json()
    assert pages["total"] == 2
    assert pages["items"][0] == {"page_number": 1, "text": "Atlas pays within 30 days", "char_count": 25, "ocr": False}


async def test_pages_copy_the_organization_id(client, team, storage, db_session):
    doc = await upload(client, team)
    await process(db_session, storage, doc)

    rows = (await db_session.scalars(select(DocumentPage))).all()

    assert {str(r.organization_id) for r in rows} == {team.id}


async def test_docx_sections_and_metadata(client, team, storage, db_session):
    doc = await upload(client, team, name="handbook.docx", content=files.rich_docx())

    await process(db_session, storage, doc)

    body = (await client.get(docs_url(team, f"/{doc['id']}"), headers=team.headers["owner"])).json()
    assert body["page_kind"] == "section"
    assert body["extracted_metadata"]["title"] == "Employee handbook"


async def test_scanned_pdf_with_ocr_marks_ocr_pages(client, team, storage, db_session):
    doc = await upload(client, team, name="scan.pdf", content=files.scanned_pdf(pages=1))

    await process(db_session, storage, doc, ocr=files.FakeOcr())

    pages = (await client.get(docs_url(team, f"/{doc['id']}/pages"), headers=team.headers["owner"])).json()
    assert pages["items"][0]["ocr"] is True


async def test_reprocessing_replaces_previous_pages(client, team, storage, db_session):
    doc = await upload(client, team)
    await process(db_session, storage, doc)
    await process(db_session, storage, doc)

    count = len((await db_session.scalars(select(DocumentPage).where(DocumentPage.document_id == uuid.UUID(doc["id"])))).all())
    assert count == 2  # not 4


# --- Worker: failures -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "content", "code"),
    [
        ("locked.pdf", files.encrypted_pdf(), "encrypted_pdf"),
        ("scan.pdf", files.scanned_pdf(), "needs_ocr"),
    ],
)
async def test_file_problems_fail_with_a_reason(client, team, storage, db_session, name, content, code):
    doc = await upload(client, team, name=name, content=content)

    outcome = await process(db_session, storage, doc)

    assert outcome == "failed"
    body = (await client.get(docs_url(team, f"/{doc['id']}"), headers=team.headers["owner"])).json()
    assert body["status"] == "failed"
    assert body["processing_error"] == code


async def test_missing_file_fails_cleanly(client, team, storage, db_session):
    doc = await upload(client, team)
    await storage.delete(f"{team.id}/{doc['id']}")

    assert await process(db_session, storage, doc) == "failed"
    row = await db_session.get(Document, uuid.UUID(doc["id"]))
    assert row.processing_error == "file_missing"


async def test_attempts_are_counted(client, team, storage, db_session):
    doc = await upload(client, team)
    await process(db_session, storage, doc)

    row = await db_session.get(Document, uuid.UUID(doc["id"]))
    assert row.processing_attempts == 1


async def test_duplicate_messages_are_ignored_while_processing(client, team, storage, db_session):
    doc = await upload(client, team)
    await db_session.execute(
        update(Document).where(Document.id == uuid.UUID(doc["id"])).values(status="processing", processing_started_at=utcnow())
    )
    await db_session.commit()

    assert await process(db_session, storage, doc) == "already_processing"


async def test_deleted_documents_and_organizations_are_skipped(client, team, storage, db_session):
    doc = await upload(client, team)
    await client.delete(f"{ORGS}/{team.id}", headers=team.headers["owner"])

    assert await process(db_session, storage, doc) == "organization_deleted"
    outcome = await processing.process_document(
        db_session, storage, uuid.uuid4(), ocr=None, embedder=files.FakeEmbedder()
    )
    assert outcome == "missing_or_locked"


async def test_mark_failed_after_retries(client, team, storage, db_session):
    doc = await upload(client, team)

    await processing.mark_failed(db_session, uuid.UUID(doc["id"]), "processing_failed")

    row = await db_session.get(Document, uuid.UUID(doc["id"]))
    assert (row.status, row.processing_error) == ("failed", "processing_failed")


# --- Sweeper -------------------------------------------------------------------------------------


async def _age(db_session, doc_id: str, **values) -> None:
    await db_session.execute(update(Document).where(Document.id == uuid.UUID(doc_id)).values(**values))
    await db_session.commit()


async def test_sweeper_finds_documents_never_picked_up(client, team, storage, db_session):
    fresh = await upload(client, team, name="fresh.pdf")
    stale = await upload(client, team, name="stale.pdf")
    await _age(db_session, stale["id"], updated_at=utcnow() - timedelta(minutes=10))

    ids = await processing.find_stuck_documents(db_session)

    assert uuid.UUID(stale["id"]) in ids
    assert uuid.UUID(fresh["id"]) not in ids


async def test_sweeper_requeues_abandoned_processing_then_gives_up(client, team, storage, db_session):
    doc = await upload(client, team)
    long_ago = utcnow() - timedelta(hours=1)
    await _age(db_session, doc["id"], status="processing", processing_started_at=long_ago, processing_attempts=1)

    assert uuid.UUID(doc["id"]) in await processing.find_stuck_documents(db_session)

    await _age(db_session, doc["id"], processing_attempts=settings.processing_max_retries + 1)
    assert uuid.UUID(doc["id"]) not in await processing.find_stuck_documents(db_session)
    assert await processing.fail_abandoned_documents(db_session) == 1
    row = await db_session.get(Document, uuid.UUID(doc["id"]))
    assert (row.status, row.processing_error) == ("failed", "processing_failed")


# --- API: re-process + pages --------------------------------------------------------------------


async def test_reprocess_a_failed_document(client, team, storage, db_session, job_queue):
    doc = await upload(client, team, name="locked.pdf", content=files.encrypted_pdf(), who="employee")
    await process(db_session, storage, doc)
    job_queue.documents.clear()

    response = await client.post(docs_url(team, f"/{doc['id']}/process"), headers=team.headers["employee"])

    assert response.status_code == 202
    assert response.json()["status"] == "uploaded"
    assert response.json()["processing_error"] is None
    assert job_queue.documents == [uuid.UUID(doc["id"])]


@pytest.mark.parametrize(("uploader", "who", "expected"), [("owner", "employee", 403), ("employee", "admin", 202)])
async def test_who_can_reprocess(client, team, storage, uploader, who, expected):
    doc = await upload(client, team, who=uploader)

    response = await client.post(docs_url(team, f"/{doc['id']}/process"), headers=team.headers[who])

    assert response.status_code == expected


async def test_cannot_reprocess_while_processing(client, team, storage, db_session):
    doc = await upload(client, team)
    await _age(db_session, doc["id"], status="processing", processing_started_at=utcnow())

    response = await client.post(docs_url(team, f"/{doc['id']}/process"), headers=team.headers["owner"])

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "already_processing"


async def test_pages_are_paginated(client, team, storage, db_session):
    doc = await upload(client, team, content=files.text_pdf([f"Page number {i} text" for i in range(1, 6)]))
    await process(db_session, storage, doc)

    body = (await client.get(docs_url(team, f"/{doc['id']}/pages?limit=2&offset=2"), headers=team.headers["owner"])).json()

    assert [p["page_number"] for p in body["items"]] == [3, 4]
    assert body["total"] == 5


async def test_pages_are_isolated_between_organizations(client, team, storage, db_session):
    doc = await upload(client, team)
    await process(db_session, storage, doc)
    other = await create_org(client, team.headers["outsider"], "Other")
    outsider = team.headers["outsider"]

    assert (await client.get(docs_url(team, f"/{doc['id']}/pages"), headers=outsider)).status_code == 404
    response = await client.get(f"{ORGS}/{other['id']}/documents/{doc['id']}/pages", headers=outsider)
    assert response.status_code == 404
    response = await client.post(f"{ORGS}/{other['id']}/documents/{doc['id']}/process", headers=outsider)
    assert response.status_code == 404
