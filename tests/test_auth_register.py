"""1.2 — Registration: POST /api/v1/auth/register"""

import pytest
from sqlalchemy import select

from app.models import User

URL = "/api/v1/auth/register"
VALID = {"email": "new@example.com", "password": "a-long-password", "full_name": "New User"}


async def test_register_success(client, db_session):
    response = await client.post(URL, json=VALID)

    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "new@example.com"
    assert body["full_name"] == "New User"
    assert body["status"] == "active"
    assert body["last_login_at"] is None
    # Internal fields never leave the server.
    for secret_field in ("password", "password_hash", "failed_login_attempts", "locked_until"):
        assert secret_field not in body

    user = await db_session.scalar(select(User).where(User.email == "new@example.com"))
    assert str(user.id) == body["id"]


async def test_password_is_stored_hashed_never_plain(client, db_session):
    await client.post(URL, json=VALID)

    user = await db_session.scalar(select(User).where(User.email == "new@example.com"))
    assert user.password_hash.startswith("$argon2id$")
    assert VALID["password"] not in user.password_hash


async def test_email_is_normalized_to_lowercase(client):
    response = await client.post(URL, json={**VALID, "email": "MiXeD@Example.COM"})

    assert response.status_code == 201
    assert response.json()["email"] == "mixed@example.com"


async def test_full_name_is_trimmed(client):
    response = await client.post(URL, json={**VALID, "full_name": "   Ali Ben Salah  "})

    assert response.json()["full_name"] == "Ali Ben Salah"


async def test_duplicate_email_rejected(client):
    assert (await client.post(URL, json=VALID)).status_code == 201

    response = await client.post(URL, json=VALID)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"


async def test_duplicate_email_with_different_case_rejected(client):
    await client.post(URL, json=VALID)

    response = await client.post(URL, json={**VALID, "email": "NEW@EXAMPLE.COM"})

    assert response.status_code == 409


@pytest.mark.parametrize(
    ("override", "field"),
    [
        ({"email": "not-an-email"}, "body.email"),
        ({"email": ""}, "body.email"),
        ({"password": "short"}, "body.password"),       # < 8 characters
        ({"password": "x" * 129}, "body.password"),     # > 128 characters
        ({"full_name": ""}, "body.full_name"),
        ({"full_name": "    "}, "body.full_name"),      # only spaces
        ({"full_name": "x" * 101}, "body.full_name"),
    ],
)
async def test_invalid_input_rejected(client, override, field):
    response = await client.post(URL, json={**VALID, **override})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert field in {d["field"] for d in error["details"]}


@pytest.mark.parametrize("missing", ["email", "password", "full_name"])
async def test_missing_field_rejected(client, missing):
    body = {k: v for k, v in VALID.items() if k != missing}

    assert (await client.post(URL, json=body)).status_code == 422


@pytest.mark.parametrize("extra", [{"status": "active"}, {"id": "x"}, {"is_admin": True}])
async def test_unknown_or_protected_fields_rejected(client, extra):
    # Nobody can register as "suspended", choose their id, or claim admin rights.
    response = await client.post(URL, json={**VALID, **extra})

    assert response.status_code == 422


async def test_validation_error_does_not_echo_password(client):
    response = await client.post(URL, json={**VALID, "password": "short"})

    assert "short" not in response.text.replace("string_too_short", "")
