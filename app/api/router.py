"""Main API router: every feature router is registered here under /api/v1."""

from fastapi import APIRouter

from app.api.routes import (
    assistant,
    audit,
    billing,
    conversations,
    auth,
    documents,
    health,
    invitations,
    members,
    notifications,
    organizations,
    users,
)

api_router = APIRouter(prefix="/api/v1")

api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(organizations.router)
api_router.include_router(members.router)
api_router.include_router(invitations.org_router)
api_router.include_router(invitations.public_router)
api_router.include_router(invitations.me_router)
api_router.include_router(documents.router)
api_router.include_router(assistant.router)
api_router.include_router(conversations.router)
api_router.include_router(notifications.router)
api_router.include_router(billing.org_router)
api_router.include_router(billing.provider_router)
api_router.include_router(audit.router)
