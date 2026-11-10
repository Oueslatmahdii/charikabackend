"""Phase 6 — Documents: upload, list/search/filter, read, update, delete, download."""

import hashlib
import uuid

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.models import Document, MembershipRole
from app.services.storage import LocalFileStorage, get_file_storage
from tests import files
from tests.helpers import ORGS, create_org


@pytest.fixture
def storage(app, tmp_path):
    """Uploaded files go to a temporary folder, deleted after the test."""
    local = LocalFileStorage(tmp_path / "storage")
    app.dependency_overrides[get_file_storage] = lambda: local
    return local


def docs_url(team, suffix: str = "") -> str:
    return f"{ORGS}/{team.id}/documents{suffix}"


async def upload(client, team, who="owner", name="contract.pdf", content=files.PDF, ctype="application/pdf", **form):
    return await client.post(
        docs_url(team), headers=team.headers[who], files={"file": (name, content, ctype)}, data=form
    )


async def uploaded(client, team, **kwargs) -> dict:
    response = await upload(client, team, **kwargs)
    assert response.status_code == 201, response.text
    return response.json()


# --- Upload ---------------------------------------------------------------------------------


async def test_upload_stores_file_and_metadata(client, team, storage, db_session):
    response = await upload(
        client, team, who="employee", name="Contract Atlas.pdf", category=" Contracts ", description="Signed 2026"
    )

    assert response.status_code == 201
    body = response.json()
    assert body["title"] == "Contract Atlas"  # defaults to the file name without extension
    assert body["original_filename"] == "Contract Atlas.pdf"
    assert body["file_type"] == "pdf"
    assert body["category"] == "Contracts"
    assert body["description"] == "Signed 2026"
    assert body["size_bytes"] == len(files.PDF)
    assert body["sha256"] == hashlib.sha256(files.PDF).hexdigest()
    assert body["status"] == "uploaded"
    assert body["uploaded_by"] == {"id": str(team.users["employee"].id), "full_name": "Employee"}
    assert "storage_key" not in body

    row = await db_session.get(Document, uuid.UUID(body["id"]))
    assert row.storage_key == f"{team.id}/{body['id']}"  # server-generated, never the file name
    assert await storage.exists(row.storage_key)


async def test_custom_title(client, team, storage):
    body = await uploaded(client, team, title="  Atlas — contrat 2026 ")

    assert body["title"] == "Atlas — contrat 2026"


@pytest.mark.parametrize(
    ("name", "content", "status", "code"),
    [
        ("virus.exe", b"MZ...", 415, "unsupported_file_type"),
        ("invoice.pdf", b"MZ\x90\x00 really a program", 422, "invalid_file"),
        ("empty.txt", b"", 422, "invalid_file"),
        ("letter.docx", files.plain_zip(), 422, "invalid_file"),
    ],
)
async def test_rejected_uploads_store_nothing(client, team, storage, db_session, name, content, status, code):
    response = await upload(client, team, name=name, content=content)

    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert (await db_session.scalars(select(Document))).all() == []
    assert not list((storage.base_dir).rglob("*")) or not any(p.is_file() for p in storage.base_dir.rglob("*"))


async def test_browser_content_type_is_ignored(client, team, storage):
    # The client claims HTML; we decide from the extension + content.
    body = await uploaded(client, team, name="notes.txt", content=files.TXT, ctype="text/html")

    download = await client.get(docs_url(team, f"/{body['id']}/download"), headers=team.headers["owner"])
    assert download.headers["content-type"] == "text/plain; charset=utf-8"


async def test_file_too_large(client, team, storage, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_size_mb", 1)

    response = await upload(client, team, name="big.txt", content=b"a" * (1024 * 1024 + 1), ctype="text/plain")

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "file_too_large"


async def test_request_body_limit_rejects_before_reading(client, team, storage):
    # Declared size above the upload limit → refused immediately (no body read).
    response = await client.post(
        docs_url(team),
        headers={**team.headers["owner"], "Content-Length": str(500 * 1024 * 1024)},
        content=b"x",
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    assert "X-Request-ID" in response.headers


async def test_json_endpoints_have_a_small_body_limit(client):
    response = await client.post(
        "/api/v1/auth/login", content=b"{" + b" " * (2 * 1024 * 1024) + b"}", headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 413


@pytest.mark.parametrize(
    ("name", "content", "ctype"),
    [("letter.docx", files.docx(), "application/octet-stream"), ("policy.md", files.MD, "text/markdown")],
)
async def test_other_supported_types(client, team, storage, name, content, ctype):
    body = await uploaded(client, team, name=name, content=content, ctype=ctype)

    assert body["file_type"] == name.rsplit(".", 1)[1]


# --- Download -------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["owner", "admin", "employee"])
async def test_every_member_can_download_exact_bytes(client, team, storage, who):
    body = await uploaded(client, team)

    response = await client.get(docs_url(team, f"/{body['id']}/download"), headers=team.headers[who])

    assert response.status_code == 200
    assert response.content == files.PDF
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "no-store" in response.headers["cache-control"]


async def test_download_keeps_non_ascii_names(client, team, storage):
    body = await uploaded(client, team, name="عقد Atlas.pdf")

    response = await client.get(docs_url(team, f"/{body['id']}/download"), headers=team.headers["owner"])

    disposition = response.headers["content-disposition"]
    assert 'filename="___ Atlas.pdf"' in disposition  # ASCII fallback for old clients
    assert "filename*=UTF-8''%D8%B9%D9%82%D8%AF%20Atlas.pdf" in disposition  # real name


def test_quotes_and_line_breaks_cannot_break_the_header():
    from app.api.routes.documents import _attachment

    header = _attachment('a"; filename="evil.exe\r\n.pdf')

    assert header.startswith('attachment; filename="a_; filename=_evil.exe')
    assert "\r" not in header and "\n" not in header
    assert header.count('"') == 2


async def test_missing_file_is_reported_as_not_found(client, team, storage, db_session):
    body = await uploaded(client, team)
    await storage.delete(f"{team.id}/{body['id']}")

    response = await client.get(docs_url(team, f"/{body['id']}/download"), headers=team.headers["owner"])

    assert response.status_code == 404


# --- List / search / filter ------------------------------------------------------------------


@pytest.fixture
async def library(client, team, storage):
    """Three documents in Acme."""
    await uploaded(client, team, name="Contract Atlas.pdf", category="Contracts")
    await uploaded(client, team, name="contract nova.docx", content=files.docx(), category="Contracts", who="admin")
    await uploaded(
        client, team, name="Remote policy.md", content=files.MD, category="HR", who="employee",
        description="Rules for 50% remote work",
    )


async def test_list_newest_first(client, team, library):
    body = (await client.get(docs_url(team), headers=team.headers["employee"])).json()

    assert body["total"] == 3
    assert [d["title"] for d in body["items"]] == ["Remote policy", "contract nova", "Contract Atlas"]


@pytest.mark.parametrize(
    ("query", "titles"),
    [
        ("q=contract", {"Contract Atlas", "contract nova"}),  # case-insensitive
        ("q=nova.docx", {"contract nova"}),  # file name
        ("q=50%25", {"Remote policy"}),  # description; "%" is literal, not a wildcard
        ("q=5_", set()),  # "_" is literal too
        ("category=Contracts", {"Contract Atlas", "contract nova"}),
        ("type=md", {"Remote policy"}),
        ("q=contract&type=pdf", {"Contract Atlas"}),
        ("status=uploaded", {"Contract Atlas", "contract nova", "Remote policy"}),
        ("status=ready", set()),
    ],
)
async def test_search_and_filters(client, team, library, query, titles):
    body = (await client.get(docs_url(team, f"?{query}"), headers=team.headers["owner"])).json()

    assert {d["title"] for d in body["items"]} == titles
    assert body["total"] == len(titles)


async def test_sort_and_paginate(client, team, library):
    body = (await client.get(docs_url(team, "?sort=title&limit=2"), headers=team.headers["owner"])).json()

    assert [d["title"] for d in body["items"]] == ["Contract Atlas", "contract nova"]
    assert body["total"] == 3


@pytest.mark.parametrize("query", ["type=exe", "status=done", "sort=random", "limit=500"])
async def test_invalid_filters_rejected(client, team, library, query):
    assert (await client.get(docs_url(team, f"?{query}"), headers=team.headers["owner"])).status_code == 422


async def test_categories_with_counts(client, team, library):
    body = (await client.get(docs_url(team, "/categories"), headers=team.headers["employee"])).json()

    assert body == [{"name": "Contracts", "count": 2}, {"name": "HR", "count": 1}]


# --- Update ---------------------------------------------------------------------------------


async def test_uploader_edits_own_document(client, team, storage):
    body = await uploaded(client, team, who="employee", category="Old", description="x")
    url = docs_url(team, f"/{body['id']}")

    response = await client.patch(
        url, headers=team.headers["employee"], json={"title": " New title ", "category": None}
    )

    assert response.status_code == 200
    assert response.json()["title"] == "New title"
    assert response.json()["category"] is None  # explicit null clears
    assert response.json()["description"] == "x"  # not sent → unchanged


@pytest.mark.parametrize(("uploader", "editor", "expected"), [
    ("owner", "employee", 403),  # employees only edit their own
    ("admin", "employee", 403),
    ("employee", "admin", 200),  # admins and owners edit any
    ("employee", "owner", 200),
    ("owner", "admin", 200),
])
async def test_who_can_edit(client, team, storage, uploader, editor, expected):
    body = await uploaded(client, team, who=uploader)

    response = await client.patch(docs_url(team, f"/{body['id']}"), headers=team.headers[editor], json={"title": "x"})

    assert response.status_code == expected


@pytest.mark.parametrize(
    "payload",
    [{"title": ""}, {"title": "x" * 201}, {"category": "x" * 51}, {"storage_key": "a/b"}, {"organization_id": str(uuid.uuid4())}, {"status": "ready"}],
)
async def test_invalid_updates_rejected(client, team, storage, payload):
    body = await uploaded(client, team)

    response = await client.patch(docs_url(team, f"/{body['id']}"), headers=team.headers["owner"], json=payload)

    assert response.status_code == 422


# --- Delete ---------------------------------------------------------------------------------


async def test_uploader_deletes_own_document_and_file(client, team, storage, db_session):
    body = await uploaded(client, team, who="employee")
    key = f"{team.id}/{body['id']}"

    response = await client.delete(docs_url(team, f"/{body['id']}"), headers=team.headers["employee"])

    assert response.status_code == 204
    assert not await storage.exists(key)
    assert (await client.get(docs_url(team, f"/{body['id']}"), headers=team.headers["owner"])).status_code == 404


@pytest.mark.parametrize(("uploader", "deleter", "expected"), [
    ("owner", "employee", 403),
    ("employee", "admin", 204),
    ("admin", "owner", 204),
])
async def test_who_can_delete(client, team, storage, uploader, deleter, expected):
    body = await uploaded(client, team, who=uploader)

    response = await client.delete(docs_url(team, f"/{body['id']}"), headers=team.headers[deleter])

    assert response.status_code == expected


async def test_a_removed_uploader_loses_edit_rights_but_the_document_stays(client, team, storage):
    body = await uploaded(client, team, who="employee")
    await client.delete(f"{ORGS}/{team.id}/members/{team.members['employee']}", headers=team.headers["owner"])

    assert (await client.get(docs_url(team, f"/{body['id']}"), headers=team.headers["owner"])).status_code == 200
    response = await client.patch(docs_url(team, f"/{body['id']}"), headers=team.headers["employee"], json={"title": "x"})
    assert response.status_code == 404  # no longer a member at all


# --- Tenant isolation -----------------------------------------------------------------------


async def test_documents_are_invisible_to_other_organizations(client, team, storage):
    body = await uploaded(client, team)
    other = await create_org(client, team.headers["outsider"], "Other")
    other_docs = f"{ORGS}/{other['id']}/documents"
    outsider = team.headers["outsider"]

    # Through Acme's URL: not a member → 404.
    assert (await client.get(docs_url(team), headers=outsider)).status_code == 404
    assert (await client.get(docs_url(team, f"/{body['id']}/download"), headers=outsider)).status_code == 404
    # Through their OWN organization's URL with Acme's document id → 404 as well.
    for method, suffix in [("GET", ""), ("GET", "/download"), ("PATCH", ""), ("DELETE", "")]:
        response = await client.request(
            method, f"{other_docs}/{body['id']}{suffix}", headers=outsider,
            **({"json": {"title": "stolen"}} if method == "PATCH" else {}),
        )
        assert response.status_code == 404, (method, suffix)
    assert (await client.get(other_docs, headers=outsider)).json()["total"] == 0
    assert (await client.get(f"{other_docs}/categories", headers=outsider)).json() == []


async def test_deleted_organization_hides_its_documents(client, team, storage):
    body = await uploaded(client, team)
    await client.delete(f"{ORGS}/{team.id}", headers=team.headers["owner"])

    response = await client.get(docs_url(team, f"/{body['id']}/download"), headers=team.headers["owner"])

    assert response.status_code == 404


async def test_suspended_member_cannot_upload_or_read(client, team, storage):
    await client.patch(
        f"{ORGS}/{team.id}/members/{team.members['employee']}", headers=team.headers["owner"], json={"status": "suspended"}
    )

    assert (await upload(client, team, who="employee")).status_code == 404
    assert (await client.get(docs_url(team), headers=team.headers["employee"])).status_code == 404


async def test_upload_requires_authentication(client, team, storage):
    response = await client.post(docs_url(team), files={"file": ("a.pdf", files.PDF, "application/pdf")})

    assert response.status_code == 401


async def test_role_permissions_include_documents(client, team):
    employee = (await client.get(f"{ORGS}/{team.id}", headers=team.headers["employee"])).json()

    assert {"documents:read", "documents:upload"} <= set(employee["permissions"])
    assert "documents:manage" not in employee["permissions"]
    assert MembershipRole.EMPLOYEE == employee["role"]
