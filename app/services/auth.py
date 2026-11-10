"""Authentication business logic: login, tokens, logout, password reset.

Token model:
- Access token  = signed JWT, 15 min, checked without a database lookup of
  the token itself. Cannot be revoked → kept short.
- Refresh token = random string, 30 days, stored (hashed) in `refresh_tokens`.
  Can be revoked → logout, password change, theft detection.
"""

import logging
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import (
    AccountDisabledError,
    AccountLockedError,
    InvalidCredentialsError,
    InvalidTokenError,
)
from app.core.security import (
    create_access_token,
    generate_token,
    hash_password,
    hash_token,
    password_needs_rehash,
    verify_dummy_password,
    verify_password,
)
from app.db.mixins import utcnow
from app.models.token import PasswordResetToken, RefreshToken, RevokeReason
from app.models.user import User
from app.schemas.auth import TokenResponse
from app.services import email_templates
from app.services.email import EmailMessage, EmailSender

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------------------
# Tokens
# ------------------------------------------------------------------------------


async def issue_tokens(db: AsyncSession, user: User) -> TokenResponse:
    """Create an access token + a new refresh token (session). Caller commits."""
    now = utcnow()
    raw_refresh_token = generate_token()
    db.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hash_token(raw_refresh_token),
            expires_at=now + timedelta(days=settings.refresh_token_expire_days),
        )
    )
    return TokenResponse(
        access_token=create_access_token(user.id, now=now),
        refresh_token=raw_refresh_token,  # the only time the raw value exists
        expires_in=settings.access_token_expire_minutes * 60,
    )


async def revoke_all_refresh_tokens(
    db: AsyncSession, user_id: uuid.UUID, reason: RevokeReason
) -> None:
    """End every session of a user ("log out everywhere"). Caller commits."""
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=utcnow(), revoked_reason=reason)
    )


# ------------------------------------------------------------------------------
# Login
# ------------------------------------------------------------------------------


async def login(db: AsyncSession, *, email: str, password: str) -> TokenResponse:
    user = await db.scalar(select(User).where(User.email == email.lower()))
    now = utcnow()

    if user is None:
        # Do the same expensive work as a real check, then fail the same way:
        # response time and message can't reveal whether the email exists.
        await verify_dummy_password(password)
        raise InvalidCredentialsError()

    ensure_not_locked(user, now)

    if not await verify_password(user.password_hash, password):
        await register_failed_login(db, user, now)
        raise InvalidCredentialsError()

    # Checked only AFTER the password is verified: otherwise anyone could learn
    # that an account exists and is suspended without knowing the password.
    if not user.is_active:
        raise AccountDisabledError()

    user.failed_login_attempts = 0
    user.locked_until = None
    user.last_login_at = now
    if password_needs_rehash(user.password_hash):
        # Hashing settings were strengthened since this hash was made: upgrade
        # it now, while we have the plain password.
        user.password_hash = await hash_password(password)

    tokens = await issue_tokens(db, user)
    await db.commit()
    logger.info("User logged in", extra={"user_id": str(user.id)})
    return tokens


def ensure_not_locked(user: User, now: datetime) -> None:
    if user.locked_until is not None and user.locked_until > now:
        retry_after = int((user.locked_until - now).total_seconds()) + 1
        raise AccountLockedError(headers={"Retry-After": str(retry_after)})


async def register_failed_login(db: AsyncSession, user: User, now: datetime) -> None:
    """Count a wrong password; lock the account at the limit. Commits."""
    # Atomic increment in SQL (not `user.failed_login_attempts += 1` in Python):
    # with parallel requests, Python-side counting could lose updates and let
    # an attacker exceed the limit.
    attempts = await db.scalar(
        update(User)
        .where(User.id == user.id)
        .values(failed_login_attempts=User.failed_login_attempts + 1)
        .returning(User.failed_login_attempts)
    )
    if attempts is not None and attempts >= settings.login_max_failed_attempts:
        await db.execute(
            update(User)
            .where(User.id == user.id)
            .values(
                failed_login_attempts=0,
                locked_until=now + timedelta(minutes=settings.login_lockout_minutes),
            )
        )
        logger.warning("Account locked after failed logins", extra={"user_id": str(user.id)})
    await db.commit()


# ------------------------------------------------------------------------------
# Refresh / logout
# ------------------------------------------------------------------------------


async def refresh(db: AsyncSession, *, refresh_token: str) -> TokenResponse:
    """Exchange a refresh token for a new pair ("rotation": the old one dies)."""
    stored = await db.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == hash_token(refresh_token))
        # Lock the row: two simultaneous refreshes with the same token can't both succeed.
        .with_for_update()
    )
    now = utcnow()

    if stored is None:
        raise InvalidTokenError()

    if stored.revoked_at is not None:
        grace = timedelta(seconds=settings.refresh_token_reuse_grace_seconds)
        within_grace = now - stored.revoked_at <= grace
        if stored.revoked_reason == RevokeReason.ROTATED and not within_grace:
            # This token was already exchanged for a new one. A legitimate
            # client never uses it again — someone probably copied it.
            # Safest reaction: end ALL sessions of this user.
            # (Within the grace window it's most likely two tabs refreshing at
            # the same moment: refuse, but don't punish the user.)
            await revoke_all_refresh_tokens(db, stored.user_id, RevokeReason.REUSE_DETECTED)
            await db.commit()
            logger.warning(
                "Rotated refresh token reused; all sessions revoked",
                extra={"user_id": str(stored.user_id)},
            )
        # Revoked by logout / password change: a device that hasn't caught up
        # yet. Normal — just refuse.
        raise InvalidTokenError()

    if stored.expires_at <= now:
        raise InvalidTokenError()

    user = await db.get(User, stored.user_id)
    if user is None or not user.is_active:
        raise InvalidTokenError()

    stored.revoked_at = now
    stored.revoked_reason = RevokeReason.ROTATED
    tokens = await issue_tokens(db, user)
    await db.commit()
    return tokens


async def logout(db: AsyncSession, *, refresh_token: str) -> None:
    """Revoke this session. Always succeeds (unknown/expired tokens are ignored)."""
    await db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.token_hash == hash_token(refresh_token),
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=utcnow(), revoked_reason=RevokeReason.LOGOUT)
    )
    await db.commit()


# ------------------------------------------------------------------------------
# Password reset
# ------------------------------------------------------------------------------


async def request_password_reset(db: AsyncSession, email_sender: EmailSender, *, email: str) -> None:
    """Send a reset link if the account exists. The caller always answers the
    same way, so this endpoint can't be used to discover registered emails."""
    user = await db.scalar(select(User).where(User.email == email.lower()))
    if user is None or not user.is_active:
        return

    now = utcnow()
    # Only the newest link should work: invalidate older unused ones.
    await db.execute(
        update(PasswordResetToken)
        .where(PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None))
        .values(used_at=now)
    )
    raw_token = generate_token()
    db.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=hash_token(raw_token),
            expires_at=now + timedelta(minutes=settings.password_reset_token_expire_minutes),
        )
    )
    await db.commit()

    link = f"{settings.frontend_url}/reset-password?token={raw_token}"
    email = email_templates.password_reset(
        user.full_name, link, settings.password_reset_token_expire_minutes
    )
    await email_sender.send(
        EmailMessage(
            to=user.email,
            subject=email.subject,
            body=email.text,
            html=email.html,
            category="password_reset",
        )
    )
    logger.info("Password reset requested", extra={"user_id": str(user.id)})


async def reset_password(db: AsyncSession, *, token: str, new_password: str) -> None:
    stored = await db.scalar(
        select(PasswordResetToken)
        .where(PasswordResetToken.token_hash == hash_token(token))
        .with_for_update()  # the same link can't be used twice in parallel
    )
    now = utcnow()
    if stored is None or stored.used_at is not None or stored.expires_at <= now:
        raise InvalidTokenError("Invalid or expired password reset link.")

    user = await db.get(User, stored.user_id)
    if user is None or not user.is_active:
        raise InvalidTokenError("Invalid or expired password reset link.")

    stored.used_at = now
    user.password_hash = await hash_password(new_password)
    # Proving control of the email is enough to unlock the account.
    user.failed_login_attempts = 0
    user.locked_until = None
    # The link came by email: the user owns this address.
    if user.email_verified_at is None:
        user.email_verified_at = now
    await revoke_all_refresh_tokens(db, user.id, RevokeReason.PASSWORD_RESET)
    await db.commit()
    logger.info("Password reset completed", extra={"user_id": str(user.id)})
