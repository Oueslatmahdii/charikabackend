"""My notifications (the bell): /api/v1/users/me/notifications"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.deps import CurrentUser, DbSession
from app.schemas.errors import ErrorResponse
from app.schemas.notification import NotificationPage, NotificationRead
from app.schemas.pagination import PaginationParams, pagination_params
from app.services import notifications as notification_service

router = APIRouter(
    prefix="/users/me/notifications",
    tags=["notifications"],
    responses={401: {"model": ErrorResponse, "description": "Not authenticated"}},
)


@router.get("", response_model=NotificationPage)
async def list_notifications(
    user: CurrentUser,
    db: DbSession,
    page: Annotated[PaginationParams, Depends(pagination_params)],
    unread_only: Annotated[bool, Query()] = False,
) -> NotificationPage:
    items, total, unread = await notification_service.list_for_user(db, user.id, page, unread_only=unread_only)
    return NotificationPage(
        items=[NotificationRead.model_validate(n) for n in items],
        total=total,
        unread=unread,
        limit=page.limit,
        offset=page.offset,
    )


@router.post("/{notification_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_read(notification_id: uuid.UUID, user: CurrentUser, db: DbSession) -> Response:
    await notification_service.mark_read(db, user.id, notification_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/read-all", status_code=status.HTTP_204_NO_CONTENT)
async def mark_all_read(user: CurrentUser, db: DbSession) -> Response:
    await notification_service.mark_all_read(db, user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
