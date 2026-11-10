"""Authentication endpoints: /api/v1/auth/...

Routes stay thin: validate input (schemas), call a service, return a schema.
"""

from fastapi import APIRouter, status

from app.core.rate_limit import RateLimit
from app.api.deps import CurrentUser, DbSession, EmailSenderDep
from app.schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    LogoutRequest,
    MessageResponse,
    RefreshRequest,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
    VerifyEmailRequest,
)
from app.schemas.errors import ErrorResponse
from app.schemas.user import UserRead
from app.services import auth as auth_service
from app.services import users as user_service
from app.services import verification as verification_service

router = APIRouter(prefix="/auth", tags=["auth"])

FORGOT_PASSWORD_MESSAGE = "If an account exists for this email, a password reset link has been sent."


@router.post(
    "/register",
    dependencies=[RateLimit("register", 10, 600)],
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    responses={409: {"model": ErrorResponse, "description": "Email already registered"}},
)
async def register(body: RegisterRequest, db: DbSession, email_sender: EmailSenderDep) -> UserRead:
    """Create an account and send the "confirm your email" link."""
    user = await user_service.register_user(
        db, email=body.email, password=body.password, full_name=body.full_name
    )
    await verification_service.send_verification(db, email_sender, user)
    return UserRead.model_validate(user)


@router.post(
    "/verify-email",
    dependencies=[RateLimit("verify_email", 20, 900)],
    response_model=UserRead,
    responses={401: {"model": ErrorResponse, "description": "Invalid or expired link"}},
)
async def verify_email(body: VerifyEmailRequest, db: DbSession) -> UserRead:
    """Confirm the email address with the token from the verification email."""
    return UserRead.model_validate(await verification_service.verify(db, body.token))


@router.post(
    "/resend-verification",
    dependencies=[RateLimit("resend_verification", 10, 3600, per="user")],
    status_code=status.HTTP_202_ACCEPTED,
    response_model=MessageResponse,
    responses={429: {"model": ErrorResponse, "description": "Asked less than a minute ago"}},
)
async def resend_verification(user: CurrentUser, db: DbSession, email_sender: EmailSenderDep) -> MessageResponse:
    await verification_service.send_verification(db, email_sender, user)
    return MessageResponse(message="If your email isn't confirmed yet, a new link is on its way.")


@router.post(
    "/login",
    dependencies=[RateLimit("login", 20, 60)],
    response_model=TokenResponse,
    responses={
        401: {"model": ErrorResponse, "description": "Invalid email or password"},
        403: {"model": ErrorResponse, "description": "Account disabled"},
        429: {"model": ErrorResponse, "description": "Account temporarily locked"},
    },
)
async def login(body: LoginRequest, db: DbSession) -> TokenResponse:
    return await auth_service.login(db, email=body.email, password=body.password)


@router.post(
    "/refresh",
    dependencies=[RateLimit("refresh", 60, 60)],
    response_model=TokenResponse,
    responses={401: {"model": ErrorResponse, "description": "Invalid or expired refresh token"}},
)
async def refresh(body: RefreshRequest, db: DbSession) -> TokenResponse:
    return await auth_service.refresh(db, refresh_token=body.refresh_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(body: LogoutRequest, db: DbSession) -> None:
    await auth_service.logout(db, refresh_token=body.refresh_token)


@router.post(
    "/forgot-password",
    dependencies=[RateLimit("forgot_password", 5, 900)],
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def forgot_password(
    body: ForgotPasswordRequest, db: DbSession, email_sender: EmailSenderDep
) -> MessageResponse:
    await auth_service.request_password_reset(db, email_sender, email=body.email)
    # Identical answer whether the email exists or not.
    return MessageResponse(message=FORGOT_PASSWORD_MESSAGE)


@router.post(
    "/reset-password",
    dependencies=[RateLimit("reset_password", 10, 900)],
    status_code=status.HTTP_204_NO_CONTENT,
    responses={401: {"model": ErrorResponse, "description": "Invalid or expired reset link"}},
)
async def reset_password(body: ResetPasswordRequest, db: DbSession) -> None:
    await auth_service.reset_password(db, token=body.token, new_password=body.new_password)
