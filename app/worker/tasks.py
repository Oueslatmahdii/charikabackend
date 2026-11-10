"""Celery tasks. They are thin: open a database session, call the service.

Celery runs plain (synchronous) functions; our code is async, so each task
runs it with asyncio.run() on a fresh event loop, with its own short-lived
database engine (NullPool: no connection is reused across event loops).
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import TypeVar

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.ai.embeddings import get_embedding_provider
from app.core.config import settings
from app.core.logging import setup_logging
from app.processing.ocr import get_ocr_engine
from app.services import processing
from app.services.jobs import PROCESS_DOCUMENT_TASK
from app.services.email import SEND_EMAIL_TASK, deliver_smtp, get_email_sender
from app.services.storage import get_file_storage
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)
setup_logging(settings.log_level, settings.log_format)

T = TypeVar("T")


def run_with_session(work: Callable[[AsyncSession], Awaitable[T]]) -> T:
    async def _run() -> T:
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as db:
                return await work(db)
        finally:
            await engine.dispose()

    return asyncio.run(_run())


@celery_app.task(
    name=PROCESS_DOCUMENT_TASK,
    bind=True,
    max_retries=settings.processing_max_retries,
)
def process_document_task(self, document_id: str) -> str:
    doc_id = uuid.UUID(document_id)
    ocr = get_ocr_engine(settings.ocr_enabled, settings.ocr_languages)
    try:
        outcome = run_with_session(
            lambda db: processing.process_document(
                db, get_file_storage(), doc_id, ocr=ocr, embedder=get_embedding_provider()
            )
        )
        logger.info("Processing outcome: %s", outcome, extra={"document_id": document_id})
        if outcome == "failed":
            run_with_session(
                lambda db: processing.send_failure_email(db, get_email_sender(), doc_id)
            )
        return outcome
    except Exception as error:
        if self.request.retries >= self.max_retries:
            logger.exception("Processing failed for good", extra={"document_id": document_id})
            run_with_session(lambda db: processing.mark_failed(db, doc_id, "processing_failed"))
            return "failed"
        # Exponential back-off: 30 s, 60 s, 120 s...
        delay = 30 * 2**self.request.retries
        logger.warning(
            "Processing error, retrying in %ss", delay, extra={"document_id": document_id}
        )
        raise self.retry(exc=error, countdown=delay) from error


@celery_app.task(name="documents.sweep")
def sweep_stuck_documents() -> int:
    """Every 5 minutes: re-queue documents nobody picked up or that a crash left behind."""
    given_up = run_with_session(processing.fail_abandoned_documents)
    if given_up:
        logger.warning("Marked %s abandoned document(s) as failed", given_up)
    ids = run_with_session(processing.find_stuck_documents)
    for doc_id in ids:
        celery_app.send_task(PROCESS_DOCUMENT_TASK, args=[str(doc_id)])
    if ids:
        logger.info("Re-queued %s stuck document(s)", len(ids))
    return len(ids)


# --- Emails (Phase 12) ------------------------------------------------------------------------


@celery_app.task(name=SEND_EMAIL_TASK, bind=True, max_retries=settings.email_max_attempts - 1)
def send_email_task(self, email_id: str) -> str:
    """Deliver one queued email by SMTP; retry with back-off; record the outcome.
    Once delivered, the body (may contain one-time links) is erased."""
    from app.db.mixins import utcnow
    from app.models.notification import EmailStatus, OutgoingEmail

    async def load(db):
        return await db.get(OutgoingEmail, uuid.UUID(email_id))

    email = run_with_session(load)
    if email is None or email.status != EmailStatus.QUEUED:
        return "skipped"
    try:
        deliver_smtp(email.to_email, email.subject, email.body_text or "", email.body_html)
    except Exception as error:
        final = self.request.retries >= self.max_retries

        async def record_failure(db):
            row = await db.get(OutgoingEmail, email.id)
            row.attempts += 1
            row.last_error = str(error)[:500]
            if final:
                row.status = EmailStatus.FAILED
            await db.commit()

        run_with_session(record_failure)
        if final:
            logger.error("Email delivery failed for good", extra={"email_id": email_id})
            return "failed"
        raise self.retry(exc=error, countdown=30 * 2**self.request.retries) from error

    async def record_success(db):
        row = await db.get(OutgoingEmail, email.id)
        row.attempts += 1
        row.status = EmailStatus.SENT
        row.sent_at = utcnow()
        row.body_text = row.body_html = None  # don't keep links/secrets at rest
        await db.commit()

    run_with_session(record_success)
    return "sent"


@celery_app.task(name="emails.sweep")
def sweep_queued_emails() -> int:
    """Re-queue emails stuck in "queued" (Redis was down when they were created)."""
    from datetime import timedelta

    from sqlalchemy import select

    from app.db.mixins import utcnow
    from app.models.notification import EmailStatus, OutgoingEmail

    async def stuck(db):
        rows = await db.scalars(
            select(OutgoingEmail.id).where(
                OutgoingEmail.status == EmailStatus.QUEUED,
                OutgoingEmail.updated_at < utcnow() - timedelta(minutes=2),
            ).limit(100)
        )
        return list(rows.all())

    ids = run_with_session(stuck)
    for email_id in ids:
        celery_app.send_task(SEND_EMAIL_TASK, args=[str(email_id)])
    return len(ids)



@celery_app.task(name="billing.renew")
def renew_subscriptions() -> dict[str, int]:
    """Hourly: end cancelled periods, downgrade unpaid ones after the grace
    period, renew the others (see services/billing.run_renewals)."""
    from app.services.billing import run_renewals

    counts = run_with_session(run_renewals)
    if any(counts.values()):
        logger.info("Billing renewals", extra=counts)
    return counts


@celery_app.task(name="maintenance.cleanup")
def cleanup_old_data() -> dict[str, int]:
    """Daily: data retention rules (see services/retention.py)."""
    from app.services.retention import cleanup
    from app.services.storage import get_file_storage

    storage = get_file_storage()
    counts = run_with_session(lambda db: cleanup(db, storage))
    logger.info("Retention cleanup", extra=counts)
    return counts
