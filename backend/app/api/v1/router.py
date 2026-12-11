"""Aggregate v1 API router."""

from fastapi import APIRouter

from app.api.v1 import (
    admin,
    alerts,
    analytics,
    auth,
    incidents,
    integrations,
    organizations,
    push,
    rules,
    services,
    silences,
    webhooks,
    ws,
)

api_v1_router = APIRouter()
api_v1_router.include_router(auth.router)
api_v1_router.include_router(organizations.router)
api_v1_router.include_router(webhooks.router)
api_v1_router.include_router(incidents.router)
api_v1_router.include_router(alerts.router)
api_v1_router.include_router(rules.router)
api_v1_router.include_router(services.router)
api_v1_router.include_router(silences.router)
api_v1_router.include_router(integrations.router)
api_v1_router.include_router(push.router)
api_v1_router.include_router(analytics.router)
api_v1_router.include_router(admin.router)
api_v1_router.include_router(ws.router)
