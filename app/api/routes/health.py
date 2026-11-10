"""Health checks.

- GET /api/v1/health        liveness:  is the process up? (no dependencies)
- GET /api/v1/health/ready  readiness: can it serve traffic? (checks PostgreSQL)

Load balancers / container platforms (e.g. AWS ECS) call these: a failed
liveness check restarts the container; a failed readiness check stops
sending it traffic until the database is reachable again.
"""

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health", tags=["health"])

DB_CHECK_TIMEOUT_SECONDS = 2


class LivenessResponse(BaseModel):
    status: Literal["ok"]


class ReadinessResponse(BaseModel):
    status: Literal["ok", "unavailable"]
    database: Literal["ok", "unavailable"]


@router.get("", response_model=LivenessResponse)
async def liveness() -> LivenessResponse:
    return LivenessResponse(status="ok")


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
)
async def readiness(response: Response, db: AsyncSession = Depends(get_db)) -> ReadinessResponse:
    try:
        # Timeout: a hanging database must not make the health check hang too.
        async with asyncio.timeout(DB_CHECK_TIMEOUT_SECONDS):
            await db.execute(text("SELECT 1"))
    except Exception:
        # Details go to the logs only — never expose DB errors publicly.
        logger.warning("Readiness check failed: database unavailable", exc_info=True)
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return ReadinessResponse(status="unavailable", database="unavailable")

    return ReadinessResponse(status="ok", database="ok")
