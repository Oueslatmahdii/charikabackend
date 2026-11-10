"""Data retention (Phase 14): keep personal data only as long as needed.

Run daily by the worker (`maintenance.cleanup`). Each rule is one DELETE:

| Data                                   | Kept for                                  |
|----------------------------------------|-------------------------------------------|
| refresh / reset / verification tokens  | 7 days after expiry (useless afterwards)  |
| read notifications                     | RETENTION_NOTIFICATIONS_DAYS (90)         |
| sent / failed email records            | RETENTION_SENT_EMAILS_DAYS (30)           |
| audit log                              | RETENTION_AUDIT_DAYS (365)                |
| AI question counters                   | 13 months (a year of usage history)       |
| webhook event ids                      | 90 days (providers retry for days, not months) |
| soft-deleted organizations             | RETENTION_DELETED_ORG_DAYS (30), then erased for good: |
|                                        | files in storage + every row (cascade)    |
"""

import logging
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.mixins import utcnow
from app.models.audit import AuditLog
from app.models.billing import BillingEvent, UsageEvent
from app.models.document import Document
from app.models.notification import EmailStatus, EmailVerificationToken, Notification, OutgoingEmail
from app.models.organization import Organization
from app.models.token import PasswordResetToken, RefreshToken
from app.services.storage import FileStorage

logger = logging.getLogger(__name__)


async def _count(db: AsyncSession, stmt) -> int:
    return (await db.execute(stmt)).rowcount or 0


async def cleanup(db: AsyncSession, storage: FileStorage, *, now: datetime | None = None) -> dict[str, int]:
    now = now or utcnow()
    days = timedelta(days=1)
    counts: dict[str, int] = {}

    token_cutoff = now - 7 * days
    counts["refresh_tokens"] = await _count(db, delete(RefreshToken).where(RefreshToken.expires_at < token_cutoff))
    counts["reset_tokens"] = await _count(
        db, delete(PasswordResetToken).where(PasswordResetToken.expires_at < token_cutoff)
    )
    counts["verification_tokens"] = await _count(
        db, delete(EmailVerificationToken).where(EmailVerificationToken.expires_at < token_cutoff)
    )
    counts["notifications"] = await _count(
        db,
        delete(Notification).where(
            Notification.read_at.is_not(None),
            Notification.created_at < now - settings.retention_notifications_days * days,
        ),
    )
    counts["emails"] = await _count(
        db,
        delete(OutgoingEmail).where(
            OutgoingEmail.status.in_([EmailStatus.SENT, EmailStatus.FAILED]),
            OutgoingEmail.created_at < now - settings.retention_sent_emails_days * days,
        ),
    )
    counts["audit_logs"] = await _count(
        db, delete(AuditLog).where(AuditLog.created_at < now - settings.retention_audit_days * days)
    )
    counts["usage_events"] = await _count(db, delete(UsageEvent).where(UsageEvent.created_at < now - 400 * days))
    counts["billing_events"] = await _count(
        db, delete(BillingEvent).where(BillingEvent.received_at < now - 90 * days)
    )
    await db.commit()

    # Organizations deleted long enough ago: erase files, then rows (FK cascade).
    expired = (
        await db.scalars(
            select(Organization.id).where(
                Organization.deleted_at.is_not(None),
                Organization.deleted_at < now - settings.retention_deleted_org_days * days,
            )
        )
    ).all()
    counts["organizations"] = 0
    counts["files"] = 0
    for organization_id in expired:
        keys = (await db.scalars(select(Document.storage_key).where(Document.organization_id == organization_id))).all()
        for key in keys:
            try:
                await storage.delete(key)
                counts["files"] += 1
            except OSError:
                logger.warning("Could not delete a stored file", extra={"organization_id": str(organization_id)})
        await db.execute(delete(Organization).where(Organization.id == organization_id))
        await db.commit()  # one organization at a time: progress survives a crash
        counts["organizations"] += 1
        logger.info("Deleted organization erased", extra={"organization_id": str(organization_id)})
    return counts
