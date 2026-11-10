from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class UserStatus(StrEnum):
    ACTIVE = "active"        # can log in
    INACTIVE = "inactive"    # account deactivated (e.g. by the user) — cannot log in
    SUSPENDED = "suspended"  # blocked by an administrator — cannot log in


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        # The database enforces the rules too, not only the Python code:
        # data stays valid even if a bug or a manual SQL query bypasses the app.
        CheckConstraint(
            "status IN ('active', 'inactive', 'suspended')", name="status_valid"
        ),
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        CheckConstraint("failed_login_attempts >= 0", name="failed_login_attempts_non_negative"),
    )

    # 320 = maximum length of an email address (64 local part + @ + 255 domain).
    email: Mapped[str] = mapped_column(String(320), unique=True)
    # Argon2id hash — the plain password is never stored anywhere.
    password_hash: Mapped[str] = mapped_column(String(255))
    full_name: Mapped[str] = mapped_column(String(100))
    # Stored as text + CHECK constraint (not a PostgreSQL ENUM type): adding a
    # new status later is a one-line constraint change instead of an ALTER TYPE.
    status: Mapped[str] = mapped_column(
        String(20), default=UserStatus.ACTIVE, server_default=UserStatus.ACTIVE
    )

    # Brute-force protection (see services/auth.py).
    failed_login_attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when the user proves they own the address (verification link,
    # password reset, or an emailed invitation). Phase 12.
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def is_active(self) -> bool:
        return self.status == UserStatus.ACTIVE

    @property
    def email_verified(self) -> bool:
        return self.email_verified_at is not None

    def __repr__(self) -> str:  # never include the password hash
        return f"<User id={self.id} email={self.email!r} status={self.status}>"
