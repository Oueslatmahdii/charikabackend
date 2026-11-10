"""1.4 / 1.5 — Profile and password change: /api/v1/users/me"""

import pytest
from sqlalchemy import select

from app.models import RefreshToken
from tests.helpers import TEST_PASSWORD, bearer, login

ME = "/api/v1/users/me"
PASSWORD = "/api/v1/users/me/password"
NEW_PASSWORD = "a-brand-new-password"


# --- Profile ------------------------------------------------------------------------


async def test_get_profile(client, user, auth_headers):
    body = (await client.get(ME, headers=auth_headers)).json()

    assert body["id"] == str(user.id)
    assert body["email"] == "alice@example.com"
    assert body["full_name"] == "Test User"
    assert "password_hash" not in body


async def test_update_full_name(client, auth_headers):
    response = await client.patch(ME, headers=auth_headers, json={"full_name": "  Alice Martin "})

    assert response.status_code == 200
    assert response.json()["full_name"] == "Alice Martin"
    assert (await client.get(ME, headers=auth_headers)).json()["full_name"] == "Alice Martin"


async def test_empty_update_changes_nothing(client, auth_headers):
    response = await client.patch(ME, headers=auth_headers, json={})

    assert response.status_code == 200
    assert response.json()["full_name"] == "Test User"


@pytest.mark.parametrize(
    "protected",
    [
        {"email": "hacker@example.com"},
        {"status": "active"},
        {"password_hash": "x"},
        {"id": "01a1bd40-d3dd-71b0-9d4d-884aceac927c"},
        {"failed_login_attempts": 0},
        {"locked_until": None},
    ],
)
async def test_protected_fields_cannot_be_changed(client, auth_headers, protected):
    response = await client.patch(ME, headers=auth_headers, json=protected)

    assert response.status_code == 422
    body = (await client.get(ME, headers=auth_headers)).json()
    assert body["email"] == "alice@example.com"
    assert body["status"] == "active"


@pytest.mark.parametrize("bad_name", ["", "   ", "x" * 101])
async def test_invalid_full_name_rejected(client, auth_headers, bad_name):
    response = await client.patch(ME, headers=auth_headers, json={"full_name": bad_name})

    assert response.status_code == 422


async def test_profile_requires_authentication(client):
    assert (await client.patch(ME, json={"full_name": "X"})).status_code == 401


async def test_users_only_see_their_own_profile(client, make_user):
    alice = await make_user(email="a@example.com", full_name="Alice")
    bob = await make_user(email="b@example.com", full_name="Bob")
    alice_tokens = await login(client, alice.email)

    body = (await client.get(ME, headers=bearer(alice_tokens["access_token"]))).json()

    assert body["id"] == str(alice.id)
    assert body["id"] != str(bob.id)


# --- Password change ------------------------------------------------------------------


async def change_password(client, headers, current=TEST_PASSWORD, new=NEW_PASSWORD):
    return await client.post(
        PASSWORD, headers=headers, json={"current_password": current, "new_password": new}
    )


async def test_change_password_success(client, user, auth_headers):
    response = await change_password(client, auth_headers)

    assert response.status_code == 200
    new_tokens = response.json()
    # Old password no longer works, new one does.
    old_login = await client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": TEST_PASSWORD}
    )
    assert old_login.status_code == 401
    await login(client, user.email, NEW_PASSWORD)
    # The returned tokens keep this device logged in.
    assert (await client.get(ME, headers=bearer(new_tokens["access_token"]))).status_code == 200


async def test_change_password_logs_out_other_sessions(client, user, db_session):
    device_a = await login(client, user.email)
    device_b = await login(client, user.email)

    response = await change_password(client, bearer(device_a["access_token"]))
    assert response.status_code == 200

    # Device B's session is over...
    refresh_b = await client.post("/api/v1/auth/refresh", json={"refresh_token": device_b["refresh_token"]})
    assert refresh_b.status_code == 401
    # ...and only the session returned by the change is still active.
    active = (await db_session.scalars(
        select(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
    )).all()
    assert len(active) == 1


async def test_wrong_current_password_rejected_without_logging_out(client, auth_headers):
    response = await change_password(client, auth_headers, current="not-my-password")

    assert response.status_code == 400  # not 401: the session is still valid
    assert response.json()["error"]["code"] == "incorrect_password"
    assert (await client.get(ME, headers=auth_headers)).status_code == 200


async def test_new_password_must_differ(client, auth_headers):
    response = await change_password(client, auth_headers, new=TEST_PASSWORD)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "password_unchanged"


@pytest.mark.parametrize("weak", ["short", "x" * 129])
async def test_new_password_validated(client, auth_headers, weak):
    assert (await change_password(client, auth_headers, new=weak)).status_code == 422


async def test_change_password_requires_authentication(client):
    response = await client.post(
        PASSWORD, json={"current_password": TEST_PASSWORD, "new_password": NEW_PASSWORD}
    )
    assert response.status_code == 401


async def test_old_device_refreshing_after_password_change_does_not_log_out_new_session(client, user):
    """Regression test: a device that missed the password change must not trigger
    theft detection and kill the session of the person who changed it."""
    laptop = await login(client, user.email)
    phone = await login(client, user.email)
    new_laptop = (await change_password(client, bearer(laptop["access_token"]))).json()

    # The phone tries its old token: refused.
    assert (await client.post("/api/v1/auth/refresh", json={"refresh_token": phone["refresh_token"]})).status_code == 401
    # The laptop that changed the password is still logged in.
    assert (await client.post("/api/v1/auth/refresh", json={"refresh_token": new_laptop["refresh_token"]})).status_code == 200


async def test_guessing_current_password_triggers_lockout(client, auth_headers, db_session, user):
    from app.core.config import settings

    for _ in range(settings.login_max_failed_attempts):
        assert (await change_password(client, auth_headers, current="guess")).status_code == 400

    # Locked: even the right current password is refused for now...
    response = await change_password(client, auth_headers)
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "account_locked"
    # ...and login is locked too (same counter).
    login_attempt = await client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": TEST_PASSWORD}
    )
    assert login_attempt.status_code == 429
