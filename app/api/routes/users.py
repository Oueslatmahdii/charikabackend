"""Current-user endpoints: /api/v1/users/me...

Every route here requires a valid access token (CurrentUser).
A user can only ever read or change their OWN account through these routes:
the user comes from the token, never from the URL or the body.
"""

from fastapi import APIRouter

from app.api.deps import CurrentUser, DbSession
from app.schemas.auth import TokenResponse
from app.schemas.errors import ErrorResponse
from app.schemas.user import PasswordChange, UserRead, UserUpdate
from app.services import users as user_service

router = APIRouter(
    prefix="/users",
    tags=["users"],
    responses={401: {"model": ErrorResponse, "description": "Not authenticated"}},
)


@router.get("/me", response_model=UserRead)
async def read_me(user: CurrentUser) -> UserRead:
    return UserRead.model_validate(user)


@router.patch("/me", response_model=UserRead)
async def update_me(body: UserUpdate, user: CurrentUser, db: DbSession) -> UserRead:
    user = await user_service.update_profile(db, user, full_name=body.full_name)
    return UserRead.model_validate(user)


@router.post(
    "/me/password",
    response_model=TokenResponse,
    responses={400: {"model": ErrorResponse, "description": "Wrong current password"}},
)
async def change_my_password(body: PasswordChange, user: CurrentUser, db: DbSession) -> TokenResponse:
    """Change password. All sessions are logged out; new tokens for this device are returned."""
    return await user_service.change_password(
        db, user, current_password=body.current_password, new_password=body.new_password
    )
