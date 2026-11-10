"""Database-level rules for the User model (1.1)."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.db.mixins import utcnow
from app.models import RefreshToken, User, UserStatus


async def test_new_user_gets_defaults(db_session):
    user = User(email="a@example.com", password_hash="x", full_name="A")
    db_session.add(user)
    await db_session.commit()

    assert isinstance(user.id, uuid.UUID) and user.id.version == 7
    assert user.status == UserStatus.ACTIVE
    assert user.failed_login_attempts == 0
    assert user.locked_until is None
    assert user.created_at.tzinfo is not None  # timezone-aware
    assert user.updated_at is not None


async def test_uuid7_ids_are_time_ordered(db_session):
    users = [User(email=f"u{i}@example.com", password_hash="x", full_name="U") for i in range(5)]
    db_session.add_all(users)
    await db_session.commit()

    ids = [u.id for u in users]
    assert ids == sorted(ids)


async def test_updated_at_changes_on_update(db_session):
    user = User(email="a@example.com", password_hash="x", full_name="A")
    db_session.add(user)
    await db_session.commit()
    first = user.updated_at

    user.full_name = "B"
    await db_session.commit()

    assert user.updated_at > first


async def test_email_unique(db_session):
    db_session.add(User(email="dup@example.com", password_hash="x", full_name="A"))
    await db_session.commit()

    db_session.add(User(email="dup@example.com", password_hash="x", full_name="B"))
    with pytest.raises(IntegrityError, match="uq_users_email"):
        await db_session.commit()
    await db_session.rollback()


@pytest.mark.parametrize(
    ("sql", "constraint"),
    [
        ("INSERT INTO users (id, email, password_hash, full_name) "
         "VALUES (gen_random_uuid(), 'UPPER@example.com', 'x', 'A')", "ck_users_email_lowercase"),
        ("INSERT INTO users (id, email, password_hash, full_name, status) "
         "VALUES (gen_random_uuid(), 'a@example.com', 'x', 'A', 'admin')", "ck_users_status_valid"),
        ("INSERT INTO users (id, email, password_hash, full_name, failed_login_attempts) "
         "VALUES (gen_random_uuid(), 'a@example.com', 'x', 'A', -1)",
         "ck_users_failed_login_attempts_non_negative"),
    ],
)
async def test_database_rejects_invalid_rows_even_from_raw_sql(db_session, sql, constraint):
    with pytest.raises(IntegrityError, match=constraint):
        await db_session.execute(text(sql))
    await db_session.rollback()


async def test_deleting_user_deletes_their_tokens(db_session):
    user = User(email="a@example.com", password_hash="x", full_name="A")
    db_session.add(user)
    await db_session.flush()
    db_session.add(
        RefreshToken(user_id=user.id, token_hash="h" * 64, expires_at=utcnow() + timedelta(days=1))
    )
    await db_session.commit()

    await db_session.delete(user)
    await db_session.commit()

    remaining = await db_session.scalars(select(RefreshToken))
    assert remaining.all() == []


async def test_token_for_unknown_user_rejected(db_session):
    db_session.add(
        RefreshToken(user_id=uuid.uuid7(), token_hash="h" * 64, expires_at=utcnow())
    )
    with pytest.raises(IntegrityError, match="fk_refresh_tokens_user_id_users"):
        await db_session.commit()
    await db_session.rollback()


def test_repr_never_contains_password_hash():
    user = User(email="a@example.com", password_hash="$argon2id$SECRET", full_name="A")

    assert "SECRET" not in repr(user)
