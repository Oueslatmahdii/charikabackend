"""Phase 14: rate limiting, security headers, CORS, audit log, data retention."""

import io
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.rate_limit import get_rate_limiter
from app.db.mixins import utcnow
from app.models import Document, Organization
from app.models.audit import AuditLog
from app.models.notification import Notification
from app.services import audit, retention
from app.services.storage import LocalFileStorage, get_file_storage
from tests.helpers import ORGS, TEST_PASSWORD

# --- Rate limiting -------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    """Fixed windows: a test crossing a minute boundary would start a new window."""
    from app.core import rate_limit

    now = 1_800_000_030.0  # 30 s into a minute
    monkeypatch.setattr(rate_limit, "_clock", lambda: now)


async def test_login_is_rate_limited_per_ip(client, user):
    body = {"email": "nobody@example.com", "password": "wrong-password-123"}
    for _ in range(20):
        assert (await client.post("/api/v1/auth/login", json=body)).status_code == 401
    response = await client.post("/api/v1/auth/login", json=body)
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "too_many_requests"
    assert response.headers["Retry-After"] == "30"  # until the end of the window
    # Even the right password is refused until the window ends.
    ok = await client.post("/api/v1/auth/login", json={"email": user.email, "password": TEST_PASSWORD})
    assert ok.status_code == 429


async def test_forgot_password_is_rate_limited(client):
    for _ in range(5):
        response = await client.post("/api/v1/auth/forgot-password", json={"email": "x@example.com"})
        assert response.status_code in (200, 202, 204)
    response = await client.post("/api/v1/auth/forgot-password", json={"email": "x@example.com"})
    assert response.status_code == 429


async def test_signed_in_limits_count_per_user_not_per_ip(client, team):
    for _ in range(20):
        response = await client.post(ORGS, headers=team.headers["employee"], json={"name": "Spam"})
        assert response.status_code == 201
    assert (await client.post(ORGS, headers=team.headers["employee"], json={"name": "Spam"})).status_code == 429
    # Same IP, another user: not affected.
    assert (await client.post(ORGS, headers=team.headers["admin"], json={"name": "Fine"})).status_code == 201


async def test_rate_limiting_can_be_disabled(client, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    body = {"email": "x@example.com"}
    for _ in range(8):
        assert (await client.post("/api/v1/auth/forgot-password", json=body)).status_code != 429


async def test_limiter_outage_lets_requests_through(app, client):
    class Down:
        async def hit(self, key, window_seconds):
            raise ConnectionError("redis down")

    app.dependency_overrides[get_rate_limiter] = lambda: Down()
    for _ in range(8):
        response = await client.post("/api/v1/auth/forgot-password", json={"email": "x@example.com"})
        assert response.status_code != 429


# --- Headers / CORS ----------------------------------------------------------------------------


async def test_security_headers_on_api_responses(client, auth_headers):
    response = await client.get("/api/v1/users/me", headers=auth_headers)
    h = response.headers
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["X-Frame-Options"] == "DENY"
    assert h["Referrer-Policy"] == "no-referrer"
    assert "default-src 'none'" in h["Content-Security-Policy"]
    assert h["Cache-Control"] == "no-store"
    assert "Strict-Transport-Security" not in h  # production only


async def test_security_headers_on_errors_too(client):
    response = await client.get("/api/v1/nothing-here")
    assert response.status_code == 404
    assert response.headers["X-Content-Type-Options"] == "nosniff"


async def test_no_cors_by_default(client):
    response = await client.options(
        "/api/v1/auth/login",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert "access-control-allow-origin" not in response.headers


# --- Audit log -----------------------------------------------------------------------------------


async def logs(client, team, who="owner", query=""):
    response = await client.get(f"{ORGS}/{team.id}/audit-logs{query}", headers=team.headers[who])
    assert response.status_code == 200, response.text
    return response.json()


async def test_important_actions_are_audited(client, team, tmp_path, app):
    app.dependency_overrides[get_file_storage] = lambda: LocalFileStorage(tmp_path)
    owner = team.headers["owner"]
    await client.patch(f"{ORGS}/{team.id}", headers=owner, json={"name": "Acme 2"})
    await client.post(f"{ORGS}/{team.id}/invitations", headers=owner, json={"email": "new@example.com"})
    await client.patch(f"{ORGS}/{team.id}/members/{team.members['employee']}", headers=owner, json={"role": "admin"})
    await client.patch(f"{ORGS}/{team.id}/members/{team.members['employee']}", headers=owner, json={"status": "suspended"})
    upload = await client.post(
        f"{ORGS}/{team.id}/documents",
        headers=team.headers["admin"],
        files={"file": ("notes.txt", b"Plain text notes.", "text/plain")},
    )
    await client.delete(f"{ORGS}/{team.id}/documents/{upload.json()['id']}", headers=owner)
    await client.post(f"{ORGS}/{team.id}/billing/checkout", headers=owner, json={"plan": "pro"})

    data = await logs(client, team)
    actions = [item["action"] for item in data["items"]]
    assert actions[:7] == [
        "document.deleted",
        "document.uploaded",
        "member.suspended",
        "member.role_changed",
        "invitation.created",
        "organization.renamed",
        "organization.created",
    ][: len(actions[:7])]
    renamed = next(i for i in data["items"] if i["action"] == "organization.renamed")
    assert renamed["details"] == {"from": "Acme", "to": "Acme 2"}
    assert renamed["actor"]["email"] == "owner@example.com"
    assert renamed["ip"]  # recorded
    role = next(i for i in data["items"] if i["action"] == "member.role_changed")
    assert role["details"] == {"from": "employee", "to": "admin"}
    assert role["target_type"] == "user"

    only_members = await logs(client, team, query="?action=member.")
    assert {i["action"] for i in only_members["items"]} == {"member.role_changed", "member.suspended"}


async def test_audit_log_is_owner_only_and_per_organization(client, team, make_user, headers_for):
    assert (await client.get(f"{ORGS}/{team.id}/audit-logs", headers=team.headers["admin"])).status_code == 403
    other = await make_user(email="other-owner@example.com")
    other_headers = await headers_for(other)
    response = await client.post(ORGS, headers=other_headers, json={"name": "Other"})
    other_org = response.json()["id"]
    await client.patch(f"{ORGS}/{other_org}", headers=other_headers, json={"name": "Other 2"})
    data = await logs(client, team)
    assert all(i["action"] != "organization.renamed" for i in data["items"])
    assert (await client.get(f"{ORGS}/{other_org}/audit-logs", headers=team.headers["owner"])).status_code == 404


async def test_billing_webhook_events_are_audited_as_system(client, team):
    from app.services import billing

    body, header = billing.sign_event(
        {"id": f"evt_{uuid.uuid4().hex}", "type": "checkout.completed", "organization_id": team.id, "plan": "pro"}
    )
    await client.post("/api/v1/billing/webhook", content=body, headers={"X-Charika-Signature": header})
    item = (await logs(client, team, query="?action=billing."))["items"][0]
    assert item["action"] == "billing.checkout.completed"
    assert item["actor"] is None


# --- Retention -----------------------------------------------------------------------------------


async def test_cleanup_erases_long_deleted_organizations_with_their_files(client, db_session, team, tmp_path):
    storage = LocalFileStorage(tmp_path)
    org_id = uuid.UUID(team.id)
    key = f"{team.id}/{uuid.uuid4()}"
    await storage.save(key, io.BytesIO(b"secret file"))
    db_session.add(
        Document(
            organization_id=org_id, title="t", original_filename="t.txt", file_type="txt",
            content_type="text/plain", size_bytes=11, sha256="0" * 64, storage_key=key,
        )
    )
    org = await db_session.get(Organization, org_id)
    org.deleted_at = utcnow() - timedelta(days=settings.retention_deleted_org_days - 1)
    await db_session.flush()

    counts = await retention.cleanup(db_session, storage)
    assert counts["organizations"] == 0  # not old enough yet
    assert await storage.exists(key)

    counts = await retention.cleanup(db_session, storage, now=utcnow() + timedelta(days=2))
    assert counts["organizations"] == 1 and counts["files"] == 1
    assert not await storage.exists(key)
    assert await db_session.get(Organization, org_id) is None
    assert (await db_session.scalars(select(Document).where(Document.organization_id == org_id))).all() == []


async def test_cleanup_keeps_unread_and_recent_notifications(db_session, user, tmp_path):
    old = utcnow() - timedelta(days=settings.retention_notifications_days + 1)
    db_session.add_all(
        [
            Notification(user_id=user.id, kind="x", title="old read", read_at=old, created_at=old),
            Notification(user_id=user.id, kind="x", title="old unread", created_at=old),
            Notification(user_id=user.id, kind="x", title="new read", read_at=utcnow()),
        ]
    )
    await db_session.flush()
    counts = await retention.cleanup(db_session, LocalFileStorage(tmp_path))
    assert counts["notifications"] == 1
    titles = set((await db_session.scalars(select(Notification.title).where(Notification.user_id == user.id))).all())
    assert titles == {"old unread", "new read"}


async def test_cleanup_purges_old_audit_rows(db_session, team, tmp_path):
    org_id = uuid.UUID(team.id)
    audit.record(db_session, org_id, actor_id=None, action="test.old")
    await db_session.flush()
    row = await db_session.scalar(select(AuditLog).where(AuditLog.action == "test.old"))
    row.created_at = utcnow() - timedelta(days=settings.retention_audit_days + 1)
    await db_session.flush()
    counts = await retention.cleanup(db_session, LocalFileStorage(tmp_path))
    assert counts["audit_logs"] >= 1
    assert await db_session.scalar(select(AuditLog).where(AuditLog.action == "test.old")) is None


@pytest.mark.parametrize("path", ["/docs"])
async def test_docs_have_their_own_csp(client, path):
    response = await client.get(path)
    assert "cdn.jsdelivr.net" in response.headers["Content-Security-Policy"]
