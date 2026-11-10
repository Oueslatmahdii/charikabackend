"""Email sending.

Routes and services depend on the `EmailSender` interface, not on a provider:

* `ConsoleEmailSender` (EMAIL_BACKEND=console): writes emails to the log.
  Development only — refuses to run in production.
* `OutboxEmailSender` (EMAIL_BACKEND=smtp): saves the email in the
  `outgoing_emails` table (status "queued") and asks the worker to deliver it
  by SMTP, with retries. Locally the SMTP server is Mailpit (catches all mail:
  http://127.0.0.1:8025); in production, any SMTP provider (AWS SES, ...).

Why an outbox: the request never waits for (or fails because of) the mail
server, every email has a tracked status, and failures are retried.
"""

import asyncio
import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage as MimeMessage
from email.utils import make_msgid
from typing import Protocol

from app.core.config import settings

logger = logging.getLogger(__name__)

SEND_EMAIL_TASK = "emails.send"


@dataclass(frozen=True)
class EmailMessage:
    to: str
    subject: str
    body: str  # plain text (always sent)
    html: str | None = None
    category: str = "general"


class EmailSender(Protocol):
    async def send(self, message: EmailMessage) -> None: ...


class ConsoleEmailSender:
    """Development only: writes the email to the application log.

    WARNING: emails can contain secrets (e.g. password-reset links), so this
    sender must never be used in production.
    """

    async def send(self, message: EmailMessage) -> None:
        logger.info(
            "EMAIL (console backend) to=%s subject=%r\n%s",
            message.to,
            message.subject,
            message.body,
        )


class OutboxEmailSender:
    """Queue the email (database row) and let the worker deliver it."""

    async def send(self, message: EmailMessage) -> None:
        from app.db.session import SessionLocal
        from app.models.notification import OutgoingEmail

        async with SessionLocal() as db:
            row = OutgoingEmail(
                to_email=message.to,
                subject=message.subject,
                category=message.category,
                body_text=message.body,
                body_html=message.html,
            )
            db.add(row)
            await db.commit()
            email_id = str(row.id)
        try:
            from app.worker.celery_app import celery_app

            await asyncio.to_thread(celery_app.send_task, SEND_EMAIL_TASK, args=[email_id], retry=False)
        except Exception:
            # Redis down: the row stays "queued"; the worker's sweeper sends it later.
            logger.warning("Could not queue email delivery", extra={"email_id": email_id}, exc_info=True)


def deliver_smtp(to: str, subject: str, text: str, html: str | None) -> None:
    """Blocking SMTP delivery (runs in the worker). Raises on failure."""
    message = MimeMessage()
    message["From"] = settings.email_from
    message["To"] = to
    message["Subject"] = subject
    message["Message-ID"] = make_msgid(domain=settings.email_from.rsplit("@", 1)[-1].strip(">") or None)
    message.set_content(text)
    if html:
        message.add_alternative(html, subtype="html")

    if settings.smtp_ssl:
        server: smtplib.SMTP = smtplib.SMTP_SSL(
            settings.smtp_host, settings.smtp_port, timeout=20, context=ssl.create_default_context()
        )
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20)
    with server:
        if settings.smtp_starttls:
            server.starttls(context=ssl.create_default_context())
        if settings.smtp_username:
            password = settings.smtp_password.get_secret_value() if settings.smtp_password else ""
            server.login(settings.smtp_username, password)
        server.send_message(message)


_console_sender = ConsoleEmailSender()
_outbox_sender = OutboxEmailSender()


def get_email_sender() -> EmailSender:
    """FastAPI dependency. Tests override it to capture sent emails."""
    if settings.email_backend == "smtp":
        return _outbox_sender
    if settings.environment == "production":
        raise RuntimeError("Configure EMAIL_BACKEND=smtp in production (the console backend logs secrets).")
    return _console_sender
