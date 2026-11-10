"""Security primitives: password hashing, JWT access tokens, random tokens.

Nothing here touches the database — these are pure functions, easy to test.
"""

import asyncio
import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.config import settings

# --------------------------------------------------------------------------
# Passwords (Argon2id)
# --------------------------------------------------------------------------
# Argon2id is deliberately slow and memory-hungry (here: 64 MiB, ~50 ms), so
# an attacker who steals the database can only test a few guesses per second
# per CPU core instead of billions. Each hash includes its own random salt.
_password_hasher = PasswordHasher()

# Used when the email does not exist, so a failed login takes the same time
# whether or not the account exists (prevents discovering emails by timing).
_DUMMY_HASH = _password_hasher.hash("dummy-password-for-timing-protection")


def _hash_password_sync(password: str) -> str:
    return _password_hasher.hash(password)


def _verify_password_sync(password_hash: str, password: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


# Hashing takes ~50 ms of pure CPU. Running it directly inside an async route
# would freeze the event loop — every other request would wait. asyncio.to_thread
# runs it in a worker thread so the server keeps serving other requests.
async def hash_password(password: str) -> str:
    return await asyncio.to_thread(_hash_password_sync, password)


async def verify_password(password_hash: str, password: str) -> bool:
    return await asyncio.to_thread(_verify_password_sync, password_hash, password)


async def verify_dummy_password(password: str) -> None:
    """Spend the same time as a real check, for unknown emails."""
    await verify_password(_DUMMY_HASH, password)


def password_needs_rehash(password_hash: str) -> bool:
    """True if the hash was made with older/weaker settings (upgrade it at next login)."""
    return _password_hasher.check_needs_rehash(password_hash)


# --------------------------------------------------------------------------
# Access tokens (JWT)
# --------------------------------------------------------------------------
ACCESS_TOKEN_TYPE = "access"


class InvalidAccessToken(Exception):
    """Token is missing, malformed, expired, or has a bad signature."""


def create_access_token(user_id: uuid.UUID, now: datetime | None = None) -> str:
    """A signed, short-lived token proving "this request comes from user X".

    The payload is only signed, NOT encrypted: anyone can read it, nobody can
    change it without the secret. Never put sensitive data in it.
    """
    now = now or datetime.now(UTC)
    payload = {
        "sub": str(user_id),  # subject: who the token is about
        "type": ACCESS_TOKEN_TYPE,  # so a different kind of token can't be used here
        "iat": now,  # issued at
        "exp": now + timedelta(minutes=settings.access_token_expire_minutes),
    }
    return jwt.encode(
        payload, settings.jwt_secret_key.get_secret_value(), algorithm=settings.jwt_algorithm
    )


def decode_access_token(token: str) -> uuid.UUID:
    """Verify the token and return the user id. Raises InvalidAccessToken."""
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret_key.get_secret_value(),
            # Fixed list: never trust the algorithm written in the token itself
            # (classic attack: a token claiming alg "none").
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "type", "iat", "exp"]},
        )
        if payload["type"] != ACCESS_TOKEN_TYPE:
            raise InvalidAccessToken("wrong token type")
        return uuid.UUID(payload["sub"])
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise InvalidAccessToken(str(exc)) from exc


# --------------------------------------------------------------------------
# Opaque random tokens (refresh tokens, password-reset tokens)
# --------------------------------------------------------------------------
def generate_token() -> str:
    """256 bits of cryptographically secure randomness, URL-safe."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """SHA-256 hex digest — what we store in the database instead of the token."""
    return hashlib.sha256(token.encode()).hexdigest()
