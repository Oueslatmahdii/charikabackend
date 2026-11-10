"""Audit log: GET /api/v1/organizations/{organization_id}/audit-logs (owner only).

Filter with `?action=member.` (prefix) — e.g. `billing.`, `document.`, `invitation.`.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import DbSession, OrgPermission
from app.core.permissions import Permission
from app.schemas.audit import AuditActor, AuditLogRead
from app.schemas.errors import ErrorResponse
from app.schemas.pagination import Page, PaginationParams, pagination_params
from app.services import audit as audit_service

router = APIRouter(
    prefix="/organizations/{organization_id}/audit-logs",
    tags=["audit"],
    responses={
        401: {"model": ErrorResponse, "description": "Not authenticated"},
        403: {"model": ErrorResponse, "description": "Owners only"},
        404: {"model": ErrorResponse, "description": "Organization not found"},
    },
)

CanReadAudit = OrgPermission(Permission.AUDIT_READ)


@router.get("", response_model=Page[AuditLogRead])
async def list_audit_logs(
    ctx: CanReadAudit,
    db: DbSession,
    page: Annotated[PaginationParams, Depends(pagination_params)],
    action: Annotated[str | None, Query(max_length=50, pattern=r"^[a-z_.]+$")] = None,
) -> Page[AuditLogRead]:
    rows, total = await audit_service.list_for_organization(
        db, ctx.organization.id, limit=page.limit, offset=page.offset, action=action
    )
    return Page(
        items=[
            AuditLogRead(
                id=log.id,
                action=log.action,
                actor=AuditActor(id=user.id, full_name=user.full_name, email=user.email) if user else None,
                target_type=log.target_type,
                target_id=log.target_id,
                details=log.details,
                ip=log.ip,
                created_at=log.created_at,
            )
            for log, user in rows
        ],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )
