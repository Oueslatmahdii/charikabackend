"""Standard pagination for every list endpoint.

Request:   GET /api/v1/things?limit=20&offset=40
Response:  {"items": [...], "total": 135, "limit": 20, "offset": 40}

Usage in a route:
    async def list_things(
        page: PaginationParams = Depends(pagination_params),
        db: AsyncSession = Depends(get_db),
    ) -> Page[ThingRead]:
        items, total = await paginate(db, select(Thing).order_by(Thing.created_at), page)
        return Page(items=items, total=total, limit=page.limit, offset=page.offset)
"""

from dataclasses import dataclass
from typing import Annotated, Any, Generic, TypeVar

from fastapi import Query
from pydantic import BaseModel
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

T = TypeVar("T")

DEFAULT_LIMIT = 20
MAX_LIMIT = 100  # protects the database from "give me 1 million rows"


@dataclass(frozen=True)
class PaginationParams:
    limit: int
    offset: int


def pagination_params(
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Items per page")] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0, description="Number of items to skip")] = 0,
) -> PaginationParams:
    return PaginationParams(limit=limit, offset=offset)


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int


async def paginate(
    db: AsyncSession, stmt: Select[Any], params: PaginationParams
) -> tuple[list[Any], int]:
    """Run `stmt` for one page and count all matching rows.

    One selected entity/column → a list of values; several → a list of tuples.

    `stmt` must have an ORDER BY — without it, PostgreSQL may return rows in a
    different order on each query, so pages could repeat or skip items.
    """
    total = await db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    page_stmt = stmt.limit(params.limit).offset(params.offset)
    # column_descriptions counts selected ENTITIES (select(User) = 1), whereas
    # selected_columns would count every column of the User table.
    if len(stmt.column_descriptions) == 1:
        # select(User) → [User, User, ...]
        items: list[Any] = list((await db.scalars(page_stmt)).all())
    else:
        # select(Organization, Membership) → [(org, membership), ...]
        items = [tuple(row) for row in (await db.execute(page_stmt)).all()]
    return items, total or 0
