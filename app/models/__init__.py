"""Import every model here so Alembic sees all tables."""

from app.models.billing import (
    BillingEvent,
    Invoice,
    InvoiceStatus,
    Subscription,
    SubscriptionStatus,
    UsageEvent,
)
from app.models.conversation import Conversation, Message, MessageRole, MessageStatus
from app.models.document import (
    Document,
    DocumentChunk,
    DocumentPage,
    DocumentStatus,
    FileType,
)
from app.models.invitation import Invitation, InvitationStatus
from app.models.notification import (
    EmailStatus,
    EmailVerificationToken,
    Notification,
    OutgoingEmail,
)
from app.models.organization import Membership, MembershipRole, MembershipStatus, Organization
from app.models.token import PasswordResetToken, RefreshToken, RevokeReason
from app.models.user import User, UserStatus

from app.models.audit import AuditLog

__all__ = [
    "AuditLog",
    "BillingEvent",
    "Invoice",
    "InvoiceStatus",
    "Subscription",
    "SubscriptionStatus",
    "UsageEvent",
    "EmailStatus",
    "EmailVerificationToken",
    "Notification",
    "OutgoingEmail",
    "Conversation",
    "Message",
    "MessageRole",
    "MessageStatus",
    "Document",
    "DocumentChunk",
    "DocumentPage",
    "DocumentStatus",
    "FileType",
    "Invitation",
    "InvitationStatus",
    "Membership",
    "MembershipRole",
    "MembershipStatus",
    "Organization",
    "PasswordResetToken",
    "RefreshToken",
    "RevokeReason",
    "User",
    "UserStatus",
]
