"""Application entry point.

Run locally:
    uvicorn app.main:app --reload
"""

import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.config import settings
from app.core.errors import register_exception_handlers
from app.core.logging import setup_logging
from app.core.middleware import (
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from app.db.session import engine
from app.schemas.errors import ErrorResponse

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Code before `yield` runs at startup, code after it at shutdown."""
    logger.info("Starting %s (environment=%s)", settings.app_name, settings.environment)
    yield
    # Close all pooled database connections cleanly on shutdown.
    await engine.dispose()
    logger.info("Shutdown complete")


# Routes that accept file uploads (bigger request size limit).
UPLOAD_PATHS = re.compile(r"/api/v1/organizations/[^/]+/documents")


def create_app() -> FastAPI:
    """Build and configure the FastAPI application.

    Using a function (an "app factory") instead of building the app at import
    time lets tests create a fresh app with different settings when needed.
    """
    setup_logging(settings.log_level, settings.log_format)

    is_production = settings.environment == "production"
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        # Interactive API docs are useful locally but expose the full API
        # surface, so they are disabled in production.
        docs_url=None if is_production else "/docs",
        redoc_url=None,
        openapi_url=None if is_production else "/openapi.json",
        lifespan=lifespan,
        # Document the standard error format for every endpoint.
        responses={
            422: {"model": ErrorResponse, "description": "Validation error"},
            500: {"model": ErrorResponse, "description": "Internal server error"},
        },
    )

    # Order: the LAST added runs FIRST. RequestContext (request id + logging)
    # wraps everything, including requests refused for being too large.
    app.add_middleware(
        BodySizeLimitMiddleware,
        default_limit=1024 * 1024,  # 1 MB is plenty for JSON requests
        # the file itself + room for the other form fields and multipart framing
        upload_limit=(settings.max_upload_size_mb + 1) * 1024 * 1024,
        upload_paths=UPLOAD_PATHS,
    )
    app.add_middleware(SecurityHeadersMiddleware, hsts=is_production)
    if settings.cors_origins:  # empty by default: the browser never calls the API directly (BFF)
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
            max_age=600,
        )
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)
    app.include_router(api_router)

    return app


app = create_app()
