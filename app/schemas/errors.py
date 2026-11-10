"""Standard error response format used by every endpoint.

Example:
    {
      "error": {
        "code": "validation_error",
        "message": "Request validation failed.",
        "details": [{"field": "body.email", "message": "value is not a valid email address"}],
        "request_id": "3f2a9c..."
      }
    }

- `code` is stable and machine-readable (frontends branch on it).
- `message` is human-readable and may change.
- `request_id` lets support find the matching server logs.
"""

from typing import Any

from pydantic import BaseModel


class ErrorDetail(BaseModel):
    field: str | None = None
    message: str
    type: str | None = None


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[ErrorDetail] | dict[str, Any] | None = None
    request_id: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody
