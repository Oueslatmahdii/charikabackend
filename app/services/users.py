"""User business logic: registration, profile, password change.

Services receive plain values and a database session, enforce the rules, and
decide when to commit. They know nothing about HTTP (no Request, no status
codes) — they raise AppError subclasses that the API layer turns into responses.
"""

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, IncorrectPasswordError, PasswordUnchangedError
from app.core.security import hash_password, verify_password
from app.db.mixins import utcnow
from app.models.token import RevokeReason
from app.models.user import User
from app.schemas.auth import TokenResponse
from app.services import auth as auth_service

logger = logging.getLogger(__name__)


async def get_user_by_email(db: AsyncSession, email: str) -> User | None:
    return await db.scalar(select(User).where(User.email == email.lower()))


async def get_user_by_id(db: AsyncSession, user_id: uuid.UUID) -> User | None:
    return await db.get(User, user_id)


async def register_user(db: AsyncSession, *, email: str, password: str, full_name: str) -> User:
    # Fast, friendly check first...
    if await get_user_by_email(db, email) is not None:
        raise ConflictError("An account with this email already exists.")

    user = User(
        email=email.lower(),
        password_hash=await hash_password(password),
        full_name=full_name,
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        # ...but the UNIQUE constraint is the real guarantee: if two requests
        # register the same email at the same moment, both pass the check
        # above, and only the database can stop the second one.
        await db.rollback()
        raise ConflictError("An account with this email already exists.") from None

    logger.info("User registered", extra={"user_id": str(user.id)})
    return user


async def update_profile(db: AsyncSession, user: User, *, full_name: str | None) -> User:
    if full_name is not None:
        user.full_name = full_name
    await db.commit()
    return user


async def change_password(
    db: AsyncSession, user: User, *, current_password: str, new_password: str
) -> TokenResponse:
    """Change the password, log out every other session, return fresh tokens."""
    now = utcnow()
    # Wrong guesses here count toward the same lockout as login: otherwise
    # someone at an unlocked, logged-in computer could guess the password
    # without limit.
    auth_service.ensure_not_locked(user, now)
    if not await verify_password(user.password_hash, current_password):
        await auth_service.register_failed_login(db, user, now)
        raise IncorrectPasswordError()
    if current_password == new_password:
        raise PasswordUnchangedError()

    user.password_hash = await hash_password(new_password)
    # If someone else knew the old password and is logged in somewhere,
    # their sessions end now.
    await auth_service.revoke_all_refresh_tokens(db, user.id, RevokeReason.PASSWORD_CHANGE)
    tokens = await auth_service.issue_tokens(db, user)
    await db.commit()

    logger.info("Password changed", extra={"user_id": str(user.id)})
    return tokens
