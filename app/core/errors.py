"""Application errors and the handlers that turn them into ErrorResponse JSON.

Services raise these errors; they never build HTTP responses themselves:

    raise NotFoundError("Organization not found.")
    raise ConflictError("Email already registered.")

New error types (e.g. for authentication in Phase 1) subclass AppError.
"""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.middleware import REQUEST_ID_HEADER
from app.schemas.errors import ErrorBody, ErrorDetail, ErrorResponse

logger = logging.getLogger(__name__)


class AppError(Exception):
    status_code: int = 400
    code: str = "bad_request"
    message: str = "Bad request."

    headers: dict[str, str] | None = None

    def __init__(
        self,
        message: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ):
        self.message = message or self.message
        self.details = details
        if headers is not None:
            self.headers = headers
        super().__init__(self.message)


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"
    message = "Resource not found."


class ConflictError(AppError):
    status_code = 409
    code = "conflict"
    message = "Resource already exists or conflicts with the current state."


# --- Authentication / authorization -------------------------------------------
# 401 = "we don't know who you are" (log in again);
# 403 = "we know who you are, but you may not do this".


class AuthenticationError(AppError):
    status_code = 401
    code = "not_authenticated"
    message = "Authentication required."
    # Standard HTTP header telling clients which authentication scheme to use.
    headers = {"WWW-Authenticate": "Bearer"}


class InvalidTokenError(AuthenticationError):
    code = "invalid_token"
    message = "Invalid or expired token."


class InvalidCredentialsError(AuthenticationError):
    code = "invalid_credentials"
    # Same message whether the email or the password is wrong (no account discovery).
    message = "Invalid email or password."


class AccountLockedError(AppError):
    status_code = 429
    code = "account_locked"
    message = "Too many failed login attempts. Try again later."


class AccountDisabledError(AppError):
    status_code = 403
    code = "account_disabled"
    message = "This account is disabled."


class IncorrectPasswordError(AppError):
    # 400, not 401: the user IS authenticated; a 401 would make a frontend
    # think the session expired and log them out.
    status_code = 400
    code = "incorrect_password"
    message = "Current password is incorrect."


class PasswordUnchangedError(AppError):
    status_code = 400
    code = "password_unchanged"
    message = "The new password must be different from the current password."


class PermissionDeniedError(AppError):
    status_code = 403
    code = "permission_denied"
    message = "You do not have permission to perform this action."


# --- Organizations: membership and invitations ----------------------------------


class LastOwnerError(ConflictError):
    code = "last_owner"
    message = (
        "An organization must keep at least one active owner. "
        "Make another member owner first."
    )


class CannotModifySelfError(AppError):
    status_code = 400
    code = "cannot_modify_self"
    message = "You cannot change your own membership here. Use 'leave' instead."


class AlreadyMemberError(ConflictError):
    code = "already_member"
    message = "This person is already a member of the organization."


class InvitationPendingError(ConflictError):
    code = "invitation_pending"
    message = "An invitation for this email is already pending."


class InvalidInvitationError(NotFoundError):
    code = "invalid_invitation"
    message = "This invitation link is invalid."


class InvitationExpiredError(AppError):
    status_code = 410  # Gone: it existed, but can no longer be used
    code = "invitation_expired"
    message = "This invitation has expired. Ask for a new one."


class InvitationNotPendingError(ConflictError):
    code = "invitation_not_pending"
    message = "This invitation has already been used, declined or revoked."


class InvitationEmailMismatchError(AppError):
    status_code = 403
    code = "invitation_email_mismatch"
    message = "This invitation was sent to a different email address."


# --- Documents ----------------------------------------------------------------------


class UnsupportedFileTypeError(AppError):
    status_code = 415
    code = "unsupported_file_type"
    message = "This file type is not supported. Upload a PDF, Word (.docx), text or Markdown file."


class FileTooLargeError(AppError):
    status_code = 413
    code = "file_too_large"
    message = "This file is too large."


class InvalidFileError(AppError):
    status_code = 422
    code = "invalid_file"
    message = "This file is empty, damaged, or its content doesn't match its extension."


# --- Assistant ----------------------------------------------------------------------


class AssistantUnavailableError(AppError):
    status_code = 503
    code = "assistant_unavailable"
    message = "The assistant is unavailable right now. Please try again in a moment."


# Codes for errors raised by FastAPI/Starlette themselves (e.g. unknown URL).
_HTTP_STATUS_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    429: "too_many_requests",
}


def _error_response(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    details: list[ErrorDetail] | dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None)
    body = ErrorResponse(
        error=ErrorBody(code=code, message=message, details=details, request_id=request_id)
    )
    response_headers = dict(headers or {})
    if request_id:
        response_headers[REQUEST_ID_HEADER] = request_id
    return JSONResponse(
        status_code=status_code,
        content=body.model_dump(mode="json", exclude_none=True),
        headers=response_headers,
    )


async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return _error_response(
        request, exc.status_code, exc.code, exc.message, exc.details, headers=exc.headers
    )


async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = _HTTP_STATUS_CODES.get(exc.status_code, "http_error")
    message = exc.detail if isinstance(exc.detail, str) else "Request failed."
    return _error_response(request, exc.status_code, code, message, headers=exc.headers)


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    # Note: the submitted input values are deliberately NOT echoed back —
    # they may contain passwords or other sensitive data.
    details = [
        ErrorDetail(
            field=".".join(str(part) for part in err["loc"]),
            message=err["msg"],
            type=err["type"],
        )
        for err in exc.errors()
    ]
    return _error_response(request, 422, "validation_error", "Request validation failed.", details)


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    # Full details go to the logs; the client gets a generic message so
    # internal information (SQL, file paths, stack traces) never leaks.
    logger.exception(
        "Unhandled error on %s %s",
        request.method,
        request.url.path,
        extra={"request_id": getattr(request.state, "request_id", "-")},
    )
    return _error_response(request, 500, "internal_error", "An unexpected error occurred.")


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
