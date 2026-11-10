import pytest
from fastapi import Depends, FastAPI
from sqlalchemy import Column, Integer, MetaData, Table, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import engine, get_db
from app.schemas.pagination import Page, PaginationParams, paginate, pagination_params

_metadata = MetaData()
numbers = Table("_pagination_numbers", _metadata, Column("n", Integer, primary_key=True))


@pytest.fixture
async def numbers_table(prepare_database):
    """Temporary table with the numbers 1..25."""
    async with engine.begin() as conn:
        await conn.run_sync(_metadata.create_all)
        await conn.execute(insert(numbers), [{"n": i} for i in range(1, 26)])
    yield
    async with engine.begin() as conn:
        await conn.run_sync(_metadata.drop_all)


@pytest.fixture
def app(app: FastAPI, numbers_table) -> FastAPI:
    @app.get("/test/numbers")
    async def list_numbers(
        page: PaginationParams = Depends(pagination_params),
        db: AsyncSession = Depends(get_db),
    ) -> Page[int]:
        items, total = await paginate(db, select(numbers.c.n).order_by(numbers.c.n), page)
        return Page(items=items, total=total, limit=page.limit, offset=page.offset)

    return app


async def test_default_page(client):
    body = (await client.get("/test/numbers")).json()

    assert body["items"] == list(range(1, 21))
    assert body == {**body, "total": 25, "limit": 20, "offset": 0}


async def test_last_partial_page(client):
    body = (await client.get("/test/numbers?limit=10&offset=20")).json()

    assert body["items"] == [21, 22, 23, 24, 25]
    assert body["total"] == 25


async def test_offset_past_the_end_returns_empty_page(client):
    body = (await client.get("/test/numbers?offset=100")).json()

    assert body["items"] == []
    assert body["total"] == 25


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "offset=-1", "limit=abc"])
async def test_invalid_pagination_params_rejected(client, query):
    response = await client.get(f"/test/numbers?{query}")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_paginate_returns_entities_or_tuples(db_session, make_user):
    """select(Model) → model objects; several columns/entities → tuples.
    (Regression: select(User) was once treated as "many columns".)"""
    from app.models import User

    await make_user()
    page = PaginationParams(limit=10, offset=0)

    users, _ = await paginate(db_session, select(User).order_by(User.id), page)
    rows, _ = await paginate(db_session, select(User.id, User.email).order_by(User.id), page)

    assert isinstance(users[0], User)
    assert isinstance(rows[0], tuple) and len(rows[0]) == 2
