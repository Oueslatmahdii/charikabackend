"""Email verification (Phase 12).

Proving ownership of the email address matters because the invitation inbox
lists invitations by email: without verification, someone could register with
another person's address and see their invitations.

Ways to verify (all prove access to the mailbox):
* the link in the verification email,
* completing a password reset (the link came by email),
* accepting an invitation through its emailed link.
"""

import logging
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import AppError, InvalidTokenError
from app.core.security import generate_token, hash_token
from app.db.mixins import utcnow
from app.models.notification import EmailVerificationToken
from app.models.user import User
from app.services import email_templates
from app.services.email import EmailMessage, EmailSender

logger = logging.getLogger(__name__)

RESEND_INTERVAL = timedelta(seconds=60)


class EmailNotVerifiedError(AppError):
    status_code = 403
    code = "email_not_verified"
    message = "Confirm your email address first (check your inbox)."


class TooManyRequestsError(AppError):
    status_code = 429
    code = "too_many_requests"
    message = "Please wait a moment before trying again."


def mark_verified(user: User) -> None:
    """Call when the user proved mailbox access (caller commits)."""
    if user.email_verified_at is None:
        user.email_verified_at = utcnow()


async def send_verification(db: AsyncSession, sender: EmailSender, user: User) -> None:
    """New link (older unused ones stop working), then email it."""
    if user.email_verified:
        return
    now = utcnow()
    last = await db.scalar(
        select(EmailVerificationToken.created_at)
        .where(EmailVerificationToken.user_id == user.id)
        .order_by(EmailVerificationToken.created_at.desc())
        .limit(1)
    )
    if last is not None and now - last < RESEND_INTERVAL:
        wait = int((RESEND_INTERVAL - (now - last)).total_seconds()) + 1
        raise TooManyRequestsError(headers={"Retry-After": str(wait)}, details={"retry_after": wait})

    await db.execute(
        update(EmailVerificationToken)
        .where(EmailVerificationToken.user_id == user.id, EmailVerificationToken.used_at.is_(None))
        .values(used_at=now)
    )
    raw = generate_token()
    hours = settings.email_verification_expire_hours
    db.add(
        EmailVerificationToken(
            user_id=user.id, token_hash=hash_token(raw), expires_at=now + timedelta(hours=hours)
        )
    )
    await db.commit()

    email = email_templates.verification(user.full_name, f"{settings.frontend_url}/verify-email?token={raw}", hours)
    await sender.send(
        EmailMessage(to=user.email, subject=email.subject, body=email.text, html=email.html, category="verification")
    )
    logger.info("Verification email sent", extra={"user_id": str(user.id)})


async def verify(db: AsyncSession, token: str) -> User:
    stored = await db.scalar(
        select(EmailVerificationToken)
        .where(EmailVerificationToken.token_hash == hash_token(token))
        .with_for_update()
    )
    now = utcnow()
    if stored is None or stored.used_at is not None or stored.expires_at <= now:
        raise InvalidTokenError("Invalid or expired verification link.")
    user = await db.get(User, stored.user_id)
    if user is None or not user.is_active:
        raise InvalidTokenError("Invalid or expired verification link.")
    stored.used_at = now
    mark_verified(user)
    await db.commit()
    logger.info("Email verified", extra={"user_id": str(user.id)})
    return user


def require_verified(user: User) -> None:
    if not user.email_verified:
        raise EmailNotVerifiedError()
