"""1.3 / 1.6 — Protected endpoints, refresh-token rotation, logout."""

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.security import create_access_token, hash_token
from app.db.mixins import utcnow
from app.models import RefreshToken, UserStatus
from tests.helpers import bearer, login

ME = "/api/v1/users/me"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"


# --- Protected endpoints ---------------------------------------------------------


async def test_me_requires_a_token(client):
    response = await client.get(ME)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"
    assert response.headers["WWW-Authenticate"] == "Bearer"


async def test_me_with_valid_token(client, user, auth_headers):
    response = await client.get(ME, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["email"] == user.email


@pytest.mark.parametrize(
    "header",
    [
        "Bearer not-a-jwt",
        "Bearer ",
        "Basic dXNlcjpwYXNz",  # wrong scheme
        "eyJhbGciOiJIUzI1NiJ9.e30.x",  # missing "Bearer"
    ],
)
async def test_me_with_malformed_authorization_rejected(client, header):
    response = await client.get(ME, headers={"Authorization": header})

    assert response.status_code == 401


async def test_expired_access_token_rejected(client, user):
    old = datetime.now(UTC) - timedelta(minutes=settings.access_token_expire_minutes + 1)
    token = create_access_token(user.id, now=old)

    response = await client.get(ME, headers=bearer(token))

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"


async def test_forged_token_rejected(client, user):
    forged = jwt.encode(
        {"sub": str(user.id), "type": "access", "iat": datetime.now(UTC),
         "exp": datetime.now(UTC) + timedelta(minutes=5)},
        "attacker-does-not-know-the-real-secret-key",
        algorithm="HS256",
    )
    assert (await client.get(ME, headers=bearer(forged))).status_code == 401


async def test_refresh_token_cannot_be_used_as_access_token(client, tokens):
    response = await client.get(ME, headers=bearer(tokens["refresh_token"]))

    assert response.status_code == 401


async def test_suspended_user_is_blocked_even_with_valid_token(client, user, auth_headers, db_session):
    user.status = UserStatus.SUSPENDED
    await db_session.commit()

    response = await client.get(ME, headers=auth_headers)

    assert response.status_code == 401


async def test_deleted_user_token_rejected(client, user, auth_headers, db_session):
    await db_session.delete(user)
    await db_session.commit()

    assert (await client.get(ME, headers=auth_headers)).status_code == 401


# --- Refresh (rotation) -------------------------------------------------------------


async def test_refresh_returns_new_working_tokens(client, tokens):
    response = await client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})

    assert response.status_code == 200
    new = response.json()
    assert new["refresh_token"] != tokens["refresh_token"]
    assert (await client.get(ME, headers=bearer(new["access_token"]))).status_code == 200


async def test_refresh_token_works_only_once(client, tokens):
    first = await client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    second = await client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})

    assert first.status_code == 200
    assert second.status_code == 401


async def test_reusing_old_refresh_token_revokes_all_sessions(client, tokens, user, db_session):
    """Theft detection: if an old token comes back, someone copied it."""
    rotated = (await client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})).json()
    other_device = await login(client, user.email)
    await _age_rotation(db_session, tokens["refresh_token"], seconds=60)  # past the grace window

    # Attacker replays the old, already-rotated token.
    assert (await client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})).status_code == 401

    # Result: every session of this user is dead, including the legitimate ones.
    for token in (rotated["refresh_token"], other_device["refresh_token"]):
        assert (await client.post(REFRESH, json={"refresh_token": token})).status_code == 401
    active = await db_session.scalars(
        select(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
    )
    assert active.all() == []


async def _age_rotation(db_session, raw_token: str, seconds: int) -> None:
    """Pretend the token was rotated `seconds` ago."""
    stored = await db_session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_token))
    )
    stored.revoked_at = utcnow() - timedelta(seconds=seconds)
    await db_session.commit()


async def test_reuse_within_grace_window_is_refused_but_not_treated_as_theft(client, tokens, user):
    """Two browser tabs refreshing at the same moment with the same token:
    the second one fails, but the user must NOT be logged out everywhere."""
    first_tab = await client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    second_tab = await client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})

    assert first_tab.status_code == 200
    assert second_tab.status_code == 401
    # The session obtained by the first tab still works.
    winner = first_tab.json()["refresh_token"]
    assert (await client.post(REFRESH, json={"refresh_token": winner})).status_code == 200


async def test_expired_refresh_token_rejected(client, tokens, db_session):
    stored = await db_session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(tokens["refresh_token"]))
    )
    stored.expires_at = utcnow() - timedelta(seconds=1)
    await db_session.commit()

    response = await client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})

    assert response.status_code == 401


async def test_unknown_refresh_token_rejected(client):
    response = await client.post(REFRESH, json={"refresh_token": "made-up-token"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"


async def test_suspended_user_cannot_refresh(client, tokens, user, db_session):
    user.status = UserStatus.SUSPENDED
    await db_session.commit()

    response = await client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})

    assert response.status_code == 401


async def test_refresh_tokens_are_stored_hashed(client, tokens, db_session):
    rows = (await db_session.scalars(select(RefreshToken))).all()

    assert all(row.token_hash != tokens["refresh_token"] for row in rows)
    assert any(row.token_hash == hash_token(tokens["refresh_token"]) for row in rows)


# --- Logout ----------------------------------------------------------------------


async def test_logout_revokes_the_refresh_token(client, tokens):
    response = await client.post(LOGOUT, json={"refresh_token": tokens["refresh_token"]})

    assert response.status_code == 204
    assert (await client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})).status_code == 401


async def test_logout_only_ends_this_session(client, user):
    laptop = await login(client, user.email)
    phone = await login(client, user.email)

    await client.post(LOGOUT, json={"refresh_token": laptop["refresh_token"]})

    assert (await client.post(REFRESH, json={"refresh_token": phone["refresh_token"]})).status_code == 200


async def test_logout_is_idempotent_and_reveals_nothing(client, tokens):
    # Twice, and with an unknown token: always 204.
    for token in (tokens["refresh_token"], tokens["refresh_token"], "unknown-token"):
        assert (await client.post(LOGOUT, json={"refresh_token": token})).status_code == 204


# --- Revocation reasons (theft detection must not punish normal behaviour) --------


async def test_reuse_after_logout_does_not_end_other_sessions(client, user):
    laptop = await login(client, user.email)
    phone = await login(client, user.email)
    await client.post(LOGOUT, json={"refresh_token": laptop["refresh_token"]})

    # The laptop's old token is refused...
    assert (await client.post(REFRESH, json={"refresh_token": laptop["refresh_token"]})).status_code == 401
    # ...but this is NOT treated as theft: the phone stays logged in.
    assert (await client.post(REFRESH, json={"refresh_token": phone["refresh_token"]})).status_code == 200


async def test_revoke_reason_is_recorded(client, user, db_session):
    first = await login(client, user.email)
    await client.post(REFRESH, json={"refresh_token": first["refresh_token"]})
    second = await login(client, user.email)
    await client.post(LOGOUT, json={"refresh_token": second["refresh_token"]})

    async def reason(raw):
        row = await db_session.scalar(
            select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw))
        )
        return row.revoked_reason

    assert await reason(first["refresh_token"]) == "rotated"
    assert await reason(second["refresh_token"]) == "logout"
