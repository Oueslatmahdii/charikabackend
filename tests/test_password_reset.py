"""1.5 — Forgot password / reset password."""

import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.mixins import utcnow
from app.models import PasswordResetToken, UserStatus
from tests.helpers import TEST_PASSWORD, login

FORGOT = "/api/v1/auth/forgot-password"
RESET = "/api/v1/auth/reset-password"
NEW_PASSWORD = "my-new-secure-password"


def token_from_email(email) -> str:
    match = re.search(r"reset-password\?token=([A-Za-z0-9_-]+)", email.body)
    assert match, email.body
    return match.group(1)


async def request_reset(client, email: str):
    return await client.post(FORGOT, json={"email": email})


async def reset(client, token: str, password: str = NEW_PASSWORD):
    return await client.post(RESET, json={"token": token, "new_password": password})


async def test_forgot_password_sends_link(client, user, email_outbox):
    response = await request_reset(client, user.email)

    assert response.status_code == 202
    assert len(email_outbox) == 1
    email = email_outbox[0]
    assert email.to == user.email
    assert email.body.count(settings.frontend_url + "/reset-password?token=") == 1


async def test_unknown_email_gets_identical_answer_and_no_email(client, user, email_outbox):
    known = await request_reset(client, user.email)
    unknown = await request_reset(client, "nobody@example.com")

    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()
    assert len(email_outbox) == 1  # only the real account got an email


@pytest.mark.parametrize("status", [UserStatus.SUSPENDED, UserStatus.INACTIVE])
async def test_disabled_account_gets_no_reset_email(client, user, db_session, email_outbox, status):
    user.status = status
    await db_session.commit()

    response = await request_reset(client, user.email)

    assert response.status_code == 202
    assert email_outbox == []


async def test_reset_password_success(client, user, email_outbox):
    await request_reset(client, user.email)

    response = await reset(client, token_from_email(email_outbox[0]))

    assert response.status_code == 204
    await login(client, user.email, NEW_PASSWORD)
    old = await client.post("/api/v1/auth/login", json={"email": user.email, "password": TEST_PASSWORD})
    assert old.status_code == 401


async def test_reset_link_works_only_once(client, user, email_outbox):
    await request_reset(client, user.email)
    token = token_from_email(email_outbox[0])

    assert (await reset(client, token)).status_code == 204
    second = await reset(client, token, "another-new-password")

    assert second.status_code == 401
    assert second.json()["error"]["code"] == "invalid_token"


async def test_expired_reset_link_rejected(client, user, email_outbox, db_session):
    await request_reset(client, user.email)
    stored = await db_session.scalar(select(PasswordResetToken))
    stored.expires_at = utcnow() - timedelta(seconds=1)
    await db_session.commit()

    assert (await reset(client, token_from_email(email_outbox[0]))).status_code == 401


async def test_new_request_invalidates_older_links(client, user, email_outbox):
    await request_reset(client, user.email)
    await request_reset(client, user.email)
    old_token, new_token = (token_from_email(e) for e in email_outbox)

    assert (await reset(client, old_token)).status_code == 401
    assert (await reset(client, new_token)).status_code == 204


async def test_made_up_token_rejected(client):
    assert (await reset(client, "made-up-token")).status_code == 401


async def test_reset_validates_new_password(client, user, email_outbox):
    await request_reset(client, user.email)

    response = await reset(client, token_from_email(email_outbox[0]), "short")

    assert response.status_code == 422


async def test_reset_logs_out_all_sessions(client, user, email_outbox):
    session = await login(client, user.email)
    await request_reset(client, user.email)

    await reset(client, token_from_email(email_outbox[0]))

    refresh = await client.post("/api/v1/auth/refresh", json={"refresh_token": session["refresh_token"]})
    assert refresh.status_code == 401


async def test_reset_unlocks_a_locked_account(client, user, email_outbox, db_session):
    user.locked_until = utcnow() + timedelta(minutes=10)
    await db_session.commit()
    await request_reset(client, user.email)

    await reset(client, token_from_email(email_outbox[0]))

    await login(client, user.email, NEW_PASSWORD)  # works immediately


async def test_reset_tokens_are_stored_hashed(client, user, email_outbox, db_session):
    await request_reset(client, user.email)
    raw = token_from_email(email_outbox[0])

    stored = await db_session.scalar(select(PasswordResetToken))
    assert stored.token_hash != raw
    assert raw not in stored.token_hash
