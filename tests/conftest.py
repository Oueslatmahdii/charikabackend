"""Shared test setup.

Tests run against a SEPARATE database (`<POSTGRES_DB>_test`, e.g. charika_test)
that is dropped, re-created and migrated with Alembic at the start of every
test run. Your development data is never touched.

Requires PostgreSQL running:  docker compose up -d
"""

import os

from dotenv import dotenv_values

# --- Must run BEFORE any `app` import: settings are read at import time. ---
_base_db = os.environ.get("POSTGRES_DB") or dotenv_values(".env").get("POSTGRES_DB") or "charika"
if not _base_db.endswith("_test"):
    _base_db = f"{_base_db}_test"
os.environ["POSTGRES_DB"] = _base_db
os.environ["ENVIRONMENT"] = "test"
# Tests never send real email or touch the outbox/queue (overridden per test).
os.environ["EMAIL_BACKEND"] = "console"
# ---------------------------------------------------------------------------

import asyncio  # noqa: E402
from collections.abc import AsyncIterator  # noqa: E402

import asyncpg  # noqa: E402
import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.db.session import engine, get_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.email import EmailMessage, get_email_sender  # noqa: E402
from app.services.users import register_user  # noqa: E402
from tests.helpers import TEST_PASSWORD, bearer, login  # noqa: E402


async def _recreate_test_database() -> None:
    # Safety net: never drop a database that is not clearly a test database.
    assert settings.postgres_db.endswith("_test"), "Refusing to reset a non-test database"
    conn = await asyncpg.connect(
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        host=settings.postgres_host,
        port=settings.postgres_port,
        database="postgres",  # maintenance DB: cannot drop the DB we are connected to
    )
    try:
        # Identifiers can't be query parameters; the name is validated above.
        await conn.execute(f'DROP DATABASE IF EXISTS "{settings.postgres_db}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{settings.postgres_db}"')
    finally:
        await conn.close()


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    return Config("alembic.ini")


@pytest.fixture(scope="session")
def prepare_database(alembic_config: Config) -> None:
    """Fresh test database with all migrations applied — once per test run."""
    asyncio.run(_recreate_test_database())
    command.upgrade(alembic_config, "head")


@pytest.fixture
async def db_session(prepare_database) -> AsyncIterator[AsyncSession]:
    """A session whose changes are ALL rolled back after the test.

    The test runs inside one outer transaction. When app code calls
    `commit()`, it only commits a SAVEPOINT inside that transaction
    (join_transaction_mode="create_savepoint"). At the end we roll back the
    outer transaction: the database is exactly as before the test.
    """
    async with engine.connect() as conn:
        outer = await conn.begin()
        session = AsyncSession(
            bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield session
        finally:
            await session.close()
            await outer.rollback()


class FakeJobQueue:
    """Records queued jobs instead of sending them to Redis/Celery."""

    def __init__(self) -> None:
        self.documents: list = []

    async def enqueue_document(self, document_id) -> bool:
        self.documents.append(document_id)
        return True


@pytest.fixture
def job_queue() -> FakeJobQueue:
    return FakeJobQueue()


@pytest.fixture
def app(prepare_database, job_queue) -> FastAPI:
    from app.services.jobs import get_job_queue

    application = create_app()
    # Tests never talk to Redis: background jobs are recorded, not sent.
    application.dependency_overrides[get_job_queue] = lambda: job_queue
    # Rate limits counted in memory, fresh for every test.
    from app.core.rate_limit import MemoryRateLimiter, get_rate_limiter

    limiter = MemoryRateLimiter()
    application.dependency_overrides[get_rate_limiter] = lambda: limiter
    return application


@pytest.fixture
async def client(app: FastAPI, db_session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """HTTP client that calls the app directly in memory (no real server).

    The app uses the same rolled-back session as the test, so data created
    through the API is visible to the test and disappears afterwards.
    """

    async def _get_test_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db] = _get_test_db

    from contextlib import asynccontextmanager

    from app.db.session import get_session_factory

    @asynccontextmanager
    async def _same_session():
        yield db_session  # streamed work uses the test's rolled-back session too

    app.dependency_overrides[get_session_factory] = lambda: _same_session
    # raise_app_exceptions=False: let our 500 handler produce the response,
    # exactly like in production, instead of re-raising inside the test.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# ------------------------------------------------------------------------------
# Phase 1 helpers: users, login, emails
# ------------------------------------------------------------------------------

class FakeEmailSender:
    """Collects emails instead of sending them."""

    def __init__(self) -> None:
        self.outbox: list[EmailMessage] = []

    async def send(self, message: EmailMessage) -> None:
        self.outbox.append(message)


@pytest.fixture
def email_outbox(app: FastAPI) -> list[EmailMessage]:
    sender = FakeEmailSender()
    app.dependency_overrides[get_email_sender] = lambda: sender
    return sender.outbox


@pytest.fixture
def make_user(db_session: AsyncSession):
    """Factory: `user = await make_user(email=..., password=...)`."""
    counter = 0

    async def _make_user(
        email: str | None = None,
        password: str = TEST_PASSWORD,
        full_name: str = "Test User",
        verified: bool = True,
    ) -> User:
        nonlocal counter
        counter += 1
        user = await register_user(
            db_session,
            email=email or f"user{counter}@example.com",
            password=password,
            full_name=full_name,
        )
        if verified:  # most tests assume a confirmed email; Phase 12 tests opt out
            from app.db.mixins import utcnow

            user.email_verified_at = utcnow()
            await db_session.commit()
        return user

    return _make_user


@pytest.fixture
async def user(make_user) -> User:
    return await make_user(email="alice@example.com")


@pytest.fixture
async def tokens(client: AsyncClient, user: User) -> dict:
    return await login(client, user.email)


@pytest.fixture
def auth_headers(tokens: dict) -> dict[str, str]:
    return bearer(tokens["access_token"])


# ------------------------------------------------------------------------------
# Phase 2 helpers: organizations and memberships
# ------------------------------------------------------------------------------


@pytest.fixture
def add_member(db_session: AsyncSession):
    """Factory: put `user` into an organization directly in the database.

    There is no API for this until invitations (Phase 4), but tests need
    admins, employees and suspended members now.
    """
    import uuid

    from app.models.organization import Membership, MembershipRole, MembershipStatus

    async def _add_member(
        organization_id: str | uuid.UUID,
        user: User,
        role: MembershipRole = MembershipRole.EMPLOYEE,
        status: MembershipStatus = MembershipStatus.ACTIVE,
    ) -> Membership:
        membership = Membership(
            organization_id=uuid.UUID(str(organization_id)),
            user_id=user.id,
            role=role,
            status=status,
        )
        db_session.add(membership)
        await db_session.commit()
        return membership

    return _add_member


@pytest.fixture
def headers_for(client: AsyncClient):
    """Factory: `headers = await headers_for(user)` → Authorization header."""

    async def _headers_for(u: User) -> dict[str, str]:
        return bearer((await login(client, u.email))["access_token"])

    return _headers_for


# ------------------------------------------------------------------------------
# Phases 3–5 helpers: a ready-made team
# ------------------------------------------------------------------------------


@pytest.fixture
async def team(client: AsyncClient, make_user, add_member, headers_for, db_session: AsyncSession):
    """Organization "Acme" with an owner, an admin and an employee, plus an
    outsider (member of nothing). Access with `team.headers["admin"]`,
    `team.members["employee"]` (membership id), `team.users["owner"]`, ..."""
    from types import SimpleNamespace

    from sqlalchemy import select

    from app.models.organization import Membership, MembershipRole
    from tests.helpers import create_org

    users = {
        name: await make_user(email=f"{name}@example.com", full_name=name.title())
        for name in ("owner", "admin", "employee", "outsider")
    }
    headers = {name: await headers_for(u) for name, u in users.items()}
    org = await create_org(client, headers["owner"], "Acme")
    owner_membership = await db_session.scalar(
        select(Membership).where(Membership.user_id == users["owner"].id)
    )
    members = {
        "owner": owner_membership.id,
        "admin": (await add_member(org["id"], users["admin"], MembershipRole.ADMIN)).id,
        "employee": (await add_member(org["id"], users["employee"], MembershipRole.EMPLOYEE)).id,
    }
    return SimpleNamespace(
        org=org, id=org["id"], users=users, headers=headers, members=members
    )
