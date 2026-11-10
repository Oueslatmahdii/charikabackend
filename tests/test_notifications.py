"""Phase 12 — Email verification, email outbox + delivery, in-app notifications."""

import re
import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select

from app.models import Notification, OutgoingEmail
from app.services import email_templates, processing
from app.services.email import EmailMessage, OutboxEmailSender
from app.services.storage import LocalFileStorage, get_file_storage
from tests import files
from tests.helpers import ORGS, bearer, create_org, login

REGISTER = "/api/v1/auth/register"
VERIFY = "/api/v1/auth/verify-email"
RESEND = "/api/v1/auth/resend-verification"
NOTIFICATIONS = "/api/v1/users/me/notifications"


def token_in(message) -> str:
    match = re.search(r"token=([A-Za-z0-9_-]+)", message.body)
    assert match, message.body
    return match.group(1)


async def register(client, email="new@example.com") -> dict:
    response = await client.post(REGISTER, json={"email": email, "password": "correct-horse-battery", "full_name": "Nora"})
    assert response.status_code == 201, response.text
    return response.json()


# --- Email verification ----------------------------------------------------------------------


async def test_registration_sends_a_verification_link(client, email_outbox):
    user = await register(client)

    assert user["email_verified"] is False and user["email_verified_at"] is None
    assert len(email_outbox) == 1
    message = email_outbox[0]
    assert message.to == "new@example.com"
    assert message.category == "verification"
    assert "/verify-email?token=" in message.body
    assert message.html and "Confirm my email" in message.html


async def test_verify_email_once(client, email_outbox):
    await register(client)
    token = token_in(email_outbox[0])

    first = await client.post(VERIFY, json={"token": token})
    again = await client.post(VERIFY, json={"token": token})

    assert first.status_code == 200 and first.json()["email_verified"] is True
    assert again.status_code == 401
    headers = bearer((await login(client, "new@example.com"))["access_token"])
    assert (await client.get("/api/v1/users/me", headers=headers)).json()["email_verified"] is True


async def test_resend_is_throttled_and_replaces_the_old_link(client, email_outbox, db_session):
    await register(client)
    headers = bearer((await login(client, "new@example.com"))["access_token"])

    too_soon = await client.post(RESEND, headers=headers)
    assert too_soon.status_code == 429
    assert int(too_soon.headers["Retry-After"]) > 0

    # Pretend the first link is older than a minute, then ask again.
    from datetime import timedelta

    from sqlalchemy import update

    from app.db.mixins import utcnow
    from app.models import EmailVerificationToken

    await db_session.execute(update(EmailVerificationToken).values(created_at=utcnow() - timedelta(minutes=2)))
    await db_session.commit()
    assert (await client.post(RESEND, headers=headers)).status_code == 202
    assert len(email_outbox) == 2
    old, new = token_in(email_outbox[0]), token_in(email_outbox[1])
    assert (await client.post(VERIFY, json={"token": old})).status_code == 401  # replaced
    assert (await client.post(VERIFY, json={"token": new})).status_code == 200


async def test_resend_when_already_verified_sends_nothing(client, user, auth_headers, email_outbox):
    response = await client.post(RESEND, headers=auth_headers)

    assert response.status_code == 202
    assert email_outbox == []


async def test_password_reset_also_verifies_the_email(client, email_outbox):
    await register(client)
    await client.post("/api/v1/auth/forgot-password", json={"email": "new@example.com"})
    reset_token = token_in(email_outbox[1])

    await client.post("/api/v1/auth/reset-password", json={"token": reset_token, "new_password": "another-long-password"})

    headers = bearer((await login(client, "new@example.com", "another-long-password"))["access_token"])
    assert (await client.get("/api/v1/users/me", headers=headers)).json()["email_verified"] is True


async def test_invitation_inbox_requires_a_verified_email(client, team, email_outbox, make_user, headers_for):
    unverified = await make_user(email="new@example.com", verified=False)
    headers = await headers_for(unverified)
    invitation = (await client.post(f"{ORGS}/{team.id}/invitations", headers=team.headers["owner"], json={"email": "new@example.com"})).json()

    inbox = await client.get("/api/v1/users/me/invitations", headers=headers)
    accept = await client.post(f"/api/v1/users/me/invitations/{invitation['id']}/accept", headers=headers)

    assert inbox.status_code == 403 and inbox.json()["error"]["code"] == "email_not_verified"
    assert accept.status_code == 403
    # The emailed link still works — and proves the address.
    token = token_in(email_outbox[-1])
    assert (await client.post("/api/v1/invitations/accept", headers=headers, json={"token": token})).status_code == 200
    assert (await client.get("/api/v1/users/me", headers=headers)).json()["email_verified"] is True


# --- Emails: templates + outbox ------------------------------------------------------------------


def test_templates_escape_user_content():
    email = email_templates.invitation("<b>Eve</b>", 'Acme "<script>"', "admin", "https://x/y?token=a&b", 7)

    assert "<script>" not in email.html and "&lt;script&gt;" in email.html
    assert "<b>Eve</b>" not in email.html
    assert "Eve" in email.text and "https://x/y?token=a&b" in email.text


async def test_outbox_sender_queues_a_row_and_a_job(db_session, monkeypatch):
    import app.db.session as session_module
    from app.worker.celery_app import celery_app

    @asynccontextmanager
    async def same_session():
        yield db_session

    sent = []
    monkeypatch.setattr(session_module, "SessionLocal", same_session)
    monkeypatch.setattr(celery_app, "send_task", lambda name, args, retry: sent.append((name, args)))

    await OutboxEmailSender().send(EmailMessage(to="a@example.com", subject="Hi", body="text", html="<p>x</p>", category="test"))

    row = await db_session.scalar(select(OutgoingEmail))
    assert (row.to_email, row.status, row.category, row.attempts) == ("a@example.com", "queued", "test", 0)
    assert sent == [("emails.send", [str(row.id)])]


def _run(coro_factory):
    from app.worker.tasks import run_with_session

    return run_with_session(coro_factory)


@pytest.mark.parametrize("works", [True, False])
def test_email_delivery_task_records_the_outcome(prepare_database, monkeypatch, works):
    """Runs the real Celery task (eagerly) against the test database."""
    import app.worker.tasks as tasks

    def fake_smtp(to, subject, text, html):
        if not works:
            raise ConnectionRefusedError("SMTP down")

    monkeypatch.setattr(tasks, "deliver_smtp", fake_smtp)

    async def create(db):
        row = OutgoingEmail(to_email="t@example.com", subject="s", category="test", body_text="secret link", body_html="<p>x</p>")
        db.add(row)
        await db.commit()
        return row.id

    email_id = _run(create)
    try:
        # Last allowed attempt, so a failure is final (no retry scheduled).
        result = tasks.send_email_task.apply(args=[str(email_id)], retries=tasks.send_email_task.max_retries).get()
        row = _run(lambda db: db.get(OutgoingEmail, email_id))
        if works:
            assert result == "sent" and row.status == "sent" and row.sent_at is not None
            assert row.body_text is None and row.body_html is None  # erased after delivery
        else:
            assert result == "failed" and row.status == "failed"
            assert "SMTP down" in row.last_error
            assert row.body_text == "secret link"  # kept for a manual retry
    finally:
        async def cleanup(db):
            await db.delete(await db.get(OutgoingEmail, email_id))
            await db.commit()

        _run(cleanup)


# --- In-app notifications ------------------------------------------------------------------------


async def notifications_of(client, headers) -> dict:
    return (await client.get(NOTIFICATIONS, headers=headers)).json()


async def test_invitation_and_join_notifications(client, team, email_outbox, make_user, headers_for):
    invitee = await make_user(email="new@example.com")
    headers = await headers_for(invitee)
    await client.post(f"{ORGS}/{team.id}/invitations", headers=team.headers["owner"], json={"email": "new@example.com"})

    received = await notifications_of(client, headers)
    assert received["unread"] == 1
    assert received["items"][0]["kind"] == "invitation_received"
    assert received["items"][0]["title"] == "Owner invited you to Acme"

    token = token_in(email_outbox[-1])
    await client.post("/api/v1/invitations/accept", headers=headers, json={"token": token})
    joined = await notifications_of(client, team.headers["owner"])
    assert joined["items"][0]["kind"] == "member_joined"
    assert joined["items"][0]["link"] == f"/organizations/{team.id}/team"


async def test_role_change_notifies_the_member(client, team):
    await client.patch(f"{ORGS}/{team.id}/members/{team.members['employee']}", headers=team.headers["owner"], json={"role": "admin"})

    items = (await notifications_of(client, team.headers["employee"]))["items"]
    assert items[0]["kind"] == "role_changed" and "admin" in items[0]["title"]


async def test_document_ready_and_failed_notify_the_uploader(client, team, db_session, app, tmp_path):
    storage = LocalFileStorage(tmp_path / "s")
    app.dependency_overrides[get_file_storage] = lambda: storage
    ids = []
    for name, content in [("good.pdf", files.text_pdf(["Some text here"])), ("locked.pdf", files.encrypted_pdf())]:
        response = await client.post(f"{ORGS}/{team.id}/documents", headers=team.headers["employee"], files={"file": (name, content, "application/pdf")})
        ids.append(response.json()["id"])
        await processing.process_document(db_session, storage, uuid.UUID(ids[-1]), ocr=None, embedder=files.FakeEmbedder())

    items = (await notifications_of(client, team.headers["employee"]))["items"]
    kinds = {i["kind"]: i for i in items}
    assert kinds["document_ready"]["title"] == "“good” is ready"
    assert kinds["document_failed"]["body"] == "The PDF is password-protected."
    assert kinds["document_failed"]["link"] == f"/organizations/{team.id}/documents/{ids[1]}"


async def test_failure_email(db_session, team, client, app, tmp_path, email_outbox):
    from app.services.email import get_email_sender

    storage = LocalFileStorage(tmp_path / "s")
    app.dependency_overrides[get_file_storage] = lambda: storage
    doc = (await client.post(f"{ORGS}/{team.id}/documents", headers=team.headers["employee"], files={"file": ("locked.pdf", files.encrypted_pdf(), "application/pdf")})).json()
    await processing.process_document(db_session, storage, uuid.UUID(doc["id"]), ocr=None, embedder=files.FakeEmbedder())

    await processing.send_failure_email(db_session, app.dependency_overrides[get_email_sender](), uuid.UUID(doc["id"]))

    message = email_outbox[-1]
    assert message.to == "employee@example.com" and message.category == "document_failed"
    assert "password-protected" in message.body


async def test_mark_read_and_privacy(client, team, db_session):
    await client.patch(f"{ORGS}/{team.id}/members/{team.members['employee']}", headers=team.headers["owner"], json={"role": "admin"})
    notification = (await notifications_of(client, team.headers["employee"]))["items"][0]

    other = await client.post(f"{NOTIFICATIONS}/{notification['id']}/read", headers=team.headers["owner"])
    assert other.status_code == 404  # not yours

    assert (await client.post(f"{NOTIFICATIONS}/{notification['id']}/read", headers=team.headers["employee"])).status_code == 204
    page = await notifications_of(client, team.headers["employee"])
    assert page["unread"] == 0 and page["items"][0]["read_at"] is not None


async def test_read_all_and_unread_filter(client, team):
    for role in ("admin", "employee", "admin"):
        await client.patch(f"{ORGS}/{team.id}/members/{team.members['employee']}", headers=team.headers["owner"], json={"role": role})
    assert (await notifications_of(client, team.headers["employee"]))["unread"] == 3

    await client.post(f"{NOTIFICATIONS}/read-all", headers=team.headers["employee"])

    unread = (await client.get(f"{NOTIFICATIONS}?unread_only=true", headers=team.headers["employee"])).json()
    assert unread["total"] == 0 and unread["unread"] == 0


async def test_deleting_an_organization_removes_its_notifications(client, team, db_session):
    other = await create_org(client, team.headers["owner"], "Temp")
    from app.services.notifications import notify

    notify(db_session, user_id=team.users["owner"].id, organization_id=uuid.UUID(other["id"]), kind="x", title="t")
    await db_session.commit()
    from app.models import Organization

    await db_session.delete(await db_session.get(Organization, uuid.UUID(other["id"])))
    await db_session.commit()

    rows = (await db_session.scalars(select(Notification).where(Notification.kind == "x"))).all()
    assert rows == []


async def test_logging_in_does_not_verify_the_email(client, email_outbox):
    """Regression: a misplaced edit once marked the email verified on every login."""
    await register(client)

    headers = bearer((await login(client, "new@example.com"))["access_token"])

    assert (await client.get("/api/v1/users/me", headers=headers)).json()["email_verified"] is False
