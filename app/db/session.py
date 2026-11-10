"""Database engine and per-request sessions.

- engine:         owns a pool of reusable connections to PostgreSQL.
- SessionLocal:   factory that creates a new AsyncSession.
- get_db():       FastAPI dependency — one session per HTTP request,
                  always closed when the request ends.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings

if settings.environment == "test":
    # Tests: no pooling. Each async test runs in its own event loop, and a
    # pooled asyncpg connection cannot be reused from a different loop.
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
else:
    engine = create_async_engine(
        settings.database_url,
        # Test each pooled connection before using it; transparently replaces
        # connections the database closed (e.g. after a DB restart).
        pool_pre_ping=True,
        pool_size=5,      # connections kept open
        max_overflow=10,  # extra connections allowed under load
    )

SessionLocal = async_sessionmaker(
    engine,
    # Keep loaded attributes usable after commit. With async, re-loading an
    # expired attribute would require an `await`, which a plain attribute
    # access cannot do — a classic async SQLAlchemy error.
    expire_on_commit=False,
)


async def get_db() -> AsyncIterator[AsyncSession]:
    """Provide a database session to a route, then close it.

    Usage in a route:
        async def endpoint(db: AsyncSession = Depends(get_db)): ...

    Nothing is committed automatically: the service layer decides when to
    commit. If the request fails before a commit, closing the session rolls
    back any uncommitted changes.
    """
    async with SessionLocal() as session:
        yield session


SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


def get_session_factory() -> SessionFactory:
    """FastAPI dependency for work that outlives the route function — e.g. a
    streamed chat answer, written to the database while it is being sent.

    Usage:  async with session_factory() as db: ...
    Tests override it to reuse their rolled-back session.
    """
    return SessionLocal
