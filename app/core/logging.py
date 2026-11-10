"""Application logging.

- Every log line carries the current request ID, so all lines produced by one
  HTTP request can be found together.
- Format "text": readable lines for local development.
- Format "json": one JSON object per line — what log collectors (e.g. AWS
  CloudWatch) can search and filter by field.

Usage in any module:
    import logging
    logger = logging.getLogger(__name__)
    logger.info("User registered", extra={"user_id": str(user.id)})
"""

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime

# Request ID of the request currently being handled (set by the middleware).
# A ContextVar keeps a separate value per concurrent request in async code.
request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
# Client IP of the current request (for the audit log).
client_ip_var: ContextVar[str | None] = ContextVar("client_ip", default=None)

# Attributes present on every LogRecord; anything else came from `extra=`.
_STANDARD_ATTRS = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime", "request_id"}

_HANDLER_MARKER = "_charika_handler"


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "request_id"):
            record.request_id = request_id_var.get() or "-"
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", "-"),
        }
        # Include structured fields passed with `extra={...}`.
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


TEXT_FORMAT = "%(asctime)s %(levelname)-8s [%(request_id)s] %(name)s: %(message)s"


def setup_logging(level: str, log_format: str) -> None:
    """Configure the root logger. Safe to call more than once."""
    handler = logging.StreamHandler(sys.stdout)
    setattr(handler, _HANDLER_MARKER, True)
    handler.addFilter(RequestIdFilter())
    handler.setFormatter(JsonFormatter() if log_format == "json" else logging.Formatter(TEXT_FORMAT))

    root = logging.getLogger()
    # Replace only our own handler (keeps handlers added by tools like pytest).
    root.handlers = [h for h in root.handlers if not getattr(h, _HANDLER_MARKER, False)]
    root.addHandler(handler)
    root.setLevel(level)

    # Route uvicorn's server logs through our handler/format.
    for name in ("uvicorn", "uvicorn.error"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True
    # Our middleware logs every request (with request ID + duration),
    # so uvicorn's own access log would only duplicate it.
    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.propagate = False

    # SQL statements are very noisy; enable explicitly when debugging queries.
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("asyncio").setLevel(logging.WARNING)
