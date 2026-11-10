"""Request context middleware: request ID + one log line per request."""

import logging
import re
import time
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import client_ip_var, request_id_var

logger = logging.getLogger("app.request")

REQUEST_ID_HEADER = "X-Request-ID"
# Accept a client-provided ID only if it is short and harmless; otherwise a
# client could inject fake lines or huge values into our logs.
_VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


class RequestContextMiddleware:
    """Pure ASGI middleware (lighter and safer with async than BaseHTTPMiddleware).

    For every HTTP request it:
    1. reuses a valid incoming X-Request-ID or generates a new one,
    2. makes it available to logs (ContextVar) and handlers (request.state),
    3. adds it to the response headers,
    4. logs method, path, status code and duration.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get(REQUEST_ID_HEADER)
        if incoming and _VALID_REQUEST_ID.fullmatch(incoming):
            request_id = incoming
        else:
            request_id = uuid.uuid4().hex

        scope.setdefault("state", {})["request_id"] = request_id
        token = request_id_var.set(request_id)
        client = scope.get("client")
        ip_token = client_ip_var.set(client[0] if client else None)
        status_code = 500  # if the app crashes before responding
        start = time.perf_counter()

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000, 1)
            logger.info(
                "%s %s %s %.1fms",
                scope["method"],
                scope["path"],
                status_code,
                duration_ms,
                extra={
                    "method": scope["method"],
                    "path": scope["path"],
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                },
            )
            request_id_var.reset(token)
            client_ip_var.reset(ip_token)


# --- Request body size limit --------------------------------------------------------


class BodySizeLimitMiddleware:
    """Refuse request bodies that are too large, BEFORE they are fully received.

    Without this, a multipart upload is written entirely to a temporary file
    before our route code even runs: a 5 GB upload would fill the disk first
    and be rejected afterwards. Two checks:

    1. the declared Content-Length (cheap, immediate 413), and
    2. the bytes actually received (clients can omit or lie about the length).

    `upload_paths` get the large upload limit; everything else (JSON APIs)
    gets a small one. In production a reverse proxy / load balancer should
    enforce the same limit too (defense in depth).
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        default_limit: int,
        upload_limit: int,
        upload_paths: re.Pattern[str],
    ) -> None:
        self.app = app
        self.default_limit = default_limit
        self.upload_limit = upload_limit
        self.upload_paths = upload_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = (
            self.upload_limit
            if scope["method"] == "POST" and self.upload_paths.fullmatch(scope["path"])
            else self.default_limit
        )
        declared = Headers(scope=scope).get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            await _send_too_large(scope, send, limit)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # FastAPI re-raises HTTPException from body parsing, so this
                    # becomes a normal 413 error response (standard format).
                    from starlette.exceptions import HTTPException

                    raise HTTPException(413, _too_large_message(limit))
            return message

        await self.app(scope, limited_receive, send)


def _too_large_message(limit: int) -> str:
    return f"Request too large (maximum {limit // (1024 * 1024)} MB)."


async def _send_too_large(scope: Scope, send: Send, limit: int) -> None:
    import json

    request_id = scope.get("state", {}).get("request_id")
    error = {"code": "payload_too_large", "message": _too_large_message(limit)}
    if request_id:
        error["request_id"] = request_id
    body = json.dumps({"error": error}).encode()
    # (RequestContextMiddleware, outside this one, adds the X-Request-ID header.)
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    await send({"type": "http.response.start", "status": 413, "headers": headers})
    await send({"type": "http.response.body", "body": body})


# --- Security headers (Phase 14) ------------------------------------------------------------

# The API only returns JSON (and file downloads): nothing in it should ever be
# rendered as a page, framed, or allowed to load scripts.
API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
# Swagger UI (/docs, local only) loads its scripts and styles from a CDN.
DOCS_CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com; "
    "connect-src 'self'; frame-ancestors 'none'"
)


class SecurityHeadersMiddleware:
    """Adds browser security headers to every response.

    * nosniff: a downloaded .txt is never executed as HTML/JS;
    * frame-ancestors / X-Frame-Options: no clickjacking through iframes;
    * Referrer-Policy: URLs (which may contain ids) don't leak to other sites;
    * Cache-Control no-store on API responses: private data is never cached
      by a shared proxy;
    * HSTS only in production (HTTPS is terminated there).
    """

    def __init__(self, app: ASGIApp, *, hsts: bool) -> None:
        self.app = app
        self.hsts = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope["path"]
        docs = path in ("/docs", "/openapi.json") or path.startswith("/docs/")

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Referrer-Policy", "no-referrer")
                headers.setdefault("Content-Security-Policy", DOCS_CSP if docs else API_CSP)
                headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
                headers.setdefault("Cross-Origin-Resource-Policy", "same-site")
                headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
                if path.startswith("/api/"):
                    headers.setdefault("Cache-Control", "no-store")
                if self.hsts:
                    headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
            await send(message)

        await self.app(scope, receive, send_with_headers)
