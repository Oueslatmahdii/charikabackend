"""1.3 / 1.6 — Login, failed attempts, lockout, disabled accounts."""

from datetime import timedelta

import pytest

from app.core.config import settings
from app.core.security import decode_access_token
from app.db.mixins import utcnow
from app.models import UserStatus
from tests.helpers import TEST_PASSWORD

URL = "/api/v1/auth/login"


async def attempt(client, email, password):
    return await client.post(URL, json={"email": email, "password": password})


async def test_login_success_returns_tokens(client, user, db_session):
    response = await attempt(client, user.email, TEST_PASSWORD)

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == settings.access_token_expire_minutes * 60
    assert decode_access_token(body["access_token"]) == user.id
    assert len(body["refresh_token"]) >= 43

    await db_session.refresh(user)
    assert user.last_login_at is not None


async def test_login_email_is_case_insensitive(client, user):
    response = await attempt(client, "ALICE@Example.com", TEST_PASSWORD)

    assert response.status_code == 200


async def test_wrong_password_and_unknown_email_look_identical(client, user):
    wrong_password = await attempt(client, user.email, "wrong-password")
    unknown_email = await attempt(client, "nobody@example.com", "wrong-password")

    assert wrong_password.status_code == unknown_email.status_code == 401
    a, b = wrong_password.json()["error"], unknown_email.json()["error"]
    assert a["code"] == b["code"] == "invalid_credentials"
    assert a["message"] == b["message"] == "Invalid email or password."
    assert wrong_password.headers["WWW-Authenticate"] == "Bearer"


async def test_failed_attempts_are_counted(client, user, db_session):
    await attempt(client, user.email, "wrong-1")
    await attempt(client, user.email, "wrong-2")

    await db_session.refresh(user)
    assert user.failed_login_attempts == 2


async def test_successful_login_resets_failed_attempts(client, user, db_session):
    await attempt(client, user.email, "wrong-1")
    await attempt(client, user.email, TEST_PASSWORD)

    await db_session.refresh(user)
    assert user.failed_login_attempts == 0


async def test_account_locks_after_max_failed_attempts(client, user, db_session):
    for _ in range(settings.login_max_failed_attempts):
        response = await attempt(client, user.email, "wrong-password")
        assert response.status_code == 401

    # Now even the CORRECT password is refused while the lock lasts.
    response = await attempt(client, user.email, TEST_PASSWORD)

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "account_locked"
    retry_after = int(response.headers["Retry-After"])
    assert 0 < retry_after <= settings.login_lockout_minutes * 60 + 1

    await db_session.refresh(user)
    assert user.locked_until is not None


async def test_lock_expires_and_login_works_again(client, user, db_session):
    user.locked_until = utcnow() - timedelta(seconds=1)  # lock already over
    await db_session.commit()

    response = await attempt(client, user.email, TEST_PASSWORD)

    assert response.status_code == 200
    await db_session.refresh(user)
    assert user.locked_until is None


@pytest.mark.parametrize("status", [UserStatus.SUSPENDED, UserStatus.INACTIVE])
async def test_disabled_account_cannot_log_in(client, user, db_session, status):
    user.status = status
    await db_session.commit()

    response = await attempt(client, user.email, TEST_PASSWORD)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "account_disabled"


async def test_disabled_status_not_revealed_without_correct_password(client, user, db_session):
    user.status = UserStatus.SUSPENDED
    await db_session.commit()

    response = await attempt(client, user.email, "wrong-password")

    # Looks exactly like any other failed login.
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"


async def test_overlong_password_rejected_before_hashing(client, user):
    response = await attempt(client, user.email, "x" * 10_000)

    assert response.status_code == 422
