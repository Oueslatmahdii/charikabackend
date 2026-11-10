"""Unit tests for app/core/security.py (no database, no HTTP)."""

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core.config import settings
from app.core.security import (
    InvalidAccessToken,
    create_access_token,
    decode_access_token,
    generate_token,
    hash_password,
    hash_token,
    verify_password,
)

# --- Passwords ---------------------------------------------------------------


async def test_password_hash_is_argon2id_and_verifies():
    password_hash = await hash_password("my secret password")

    assert password_hash.startswith("$argon2id$")
    assert "my secret password" not in password_hash
    assert await verify_password(password_hash, "my secret password")


async def test_wrong_password_does_not_verify():
    password_hash = await hash_password("my secret password")

    assert not await verify_password(password_hash, "My secret password")
    assert not await verify_password(password_hash, "")


async def test_same_password_gives_different_hashes():
    # Random salt per hash: identical passwords can't be spotted in a leaked DB.
    assert await hash_password("same-password") != await hash_password("same-password")


async def test_corrupted_hash_returns_false_instead_of_crashing():
    assert not await verify_password("not-a-real-hash", "anything")


# --- Access tokens (JWT) --------------------------------------------------------


def test_access_token_round_trip():
    user_id = uuid.uuid7()

    assert decode_access_token(create_access_token(user_id)) == user_id


def test_expired_access_token_rejected():
    issued = datetime.now(UTC) - timedelta(minutes=settings.access_token_expire_minutes + 1)
    token = create_access_token(uuid.uuid7(), now=issued)

    with pytest.raises(InvalidAccessToken):
        decode_access_token(token)


def test_token_signed_with_another_secret_rejected():
    forged = jwt.encode(
        {"sub": str(uuid.uuid7()), "type": "access", "iat": datetime.now(UTC),
         "exp": datetime.now(UTC) + timedelta(minutes=5)},
        "attacker-secret-attacker-secret-attacker-secret",
        algorithm="HS256",
    )
    with pytest.raises(InvalidAccessToken):
        decode_access_token(forged)


def test_tampered_token_rejected():
    token = create_access_token(uuid.uuid7())
    header, payload, signature = token.split(".")
    tampered = f"{header}.{payload[:-2]}xx.{signature}"

    with pytest.raises(InvalidAccessToken):
        decode_access_token(tampered)


def test_unsigned_alg_none_token_rejected():
    # Classic JWT attack: a token that says "no signature needed".
    unsigned = jwt.encode(
        {"sub": str(uuid.uuid7()), "type": "access", "iat": datetime.now(UTC),
         "exp": datetime.now(UTC) + timedelta(minutes=5)},
        key=None,
        algorithm="none",
    )
    with pytest.raises(InvalidAccessToken):
        decode_access_token(unsigned)


def test_token_of_another_type_rejected():
    token = jwt.encode(
        {"sub": str(uuid.uuid7()), "type": "refresh", "iat": datetime.now(UTC),
         "exp": datetime.now(UTC) + timedelta(minutes=5)},
        settings.jwt_secret_key.get_secret_value(),
        algorithm="HS256",
    )
    with pytest.raises(InvalidAccessToken):
        decode_access_token(token)


@pytest.mark.parametrize("missing", ["sub", "type", "exp", "iat"])
def test_token_missing_required_claim_rejected(missing):
    claims = {"sub": str(uuid.uuid7()), "type": "access", "iat": datetime.now(UTC),
              "exp": datetime.now(UTC) + timedelta(minutes=5)}
    del claims[missing]
    token = jwt.encode(claims, settings.jwt_secret_key.get_secret_value(), algorithm="HS256")

    with pytest.raises(InvalidAccessToken):
        decode_access_token(token)


@pytest.mark.parametrize("garbage", ["", "abc", "a.b.c", "Bearer xyz"])
def test_garbage_token_rejected(garbage):
    with pytest.raises(InvalidAccessToken):
        decode_access_token(garbage)


# --- Random tokens ------------------------------------------------------------------


def test_generated_tokens_are_long_and_unique():
    tokens = {generate_token() for _ in range(1000)}

    assert len(tokens) == 1000
    assert all(len(t) >= 43 for t in tokens)  # 32 random bytes, base64url


def test_token_hash_is_deterministic_sha256():
    assert hash_token("abc") == hash_token("abc")
    assert hash_token("abc") != hash_token("abd")
    assert len(hash_token("abc")) == 64
