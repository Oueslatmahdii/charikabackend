"""Database layer tests."""

from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.base import Base
from app.db.session import engine, get_db


async def test_tests_use_the_test_database(db_session):
    db_name = await db_session.scalar(text("SELECT current_database()"))
    assert db_name == settings.postgres_db
    assert db_name.endswith("_test")


async def test_get_db_provides_working_session(prepare_database):
    async for session in get_db():
        assert await session.scalar(text("SELECT 1")) == 1


async def test_uncommitted_changes_are_rolled_back(prepare_database):
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE _rollback_check (id int)"))
    try:
        async for session in get_db():
            await session.execute(text("INSERT INTO _rollback_check VALUES (1)"))
            # no commit -> must be discarded when the session closes

        async for session in get_db():
            assert await session.scalar(text("SELECT count(*) FROM _rollback_check")) == 0
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DROP TABLE _rollback_check"))


async def test_fastapi_route_can_use_database_session(prepare_database):
    app = FastAPI()

    @app.get("/db-check")
    async def db_check(db: AsyncSession = Depends(get_db)):
        return {"result": await db.scalar(text("SELECT 40 + 2"))}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/db-check")

    assert response.status_code == 200
    assert response.json() == {"result": 42}


def test_base_uses_constraint_naming_convention():
    assert Base.metadata.naming_convention["pk"] == "pk_%(table_name)s"
