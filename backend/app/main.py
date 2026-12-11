"""FastAPI application factory, lifespan hooks, security middleware, and routing."""

import re
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware

from app.api.v1 import health
from app.api.v1.router import api_v1_router
from app.core.config import get_settings
from app.core.event_bus import event_bus
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, request_id_ctx
from app.core.redis_client import close_redis_client
from app.core.ws_manager import ws_manager
from app.db.session import dispose_engine
from app.workers.supervisor import supervisor

logger = structlog.get_logger(__name__)


async def _on_event_bus_message(envelope: dict) -> None:
    await ws_manager.broadcast_event(envelope)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Initialize real-time LISTEN/NOTIFY bus and background worker supervisor."""
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL, json_logs=settings.is_production)
    event_bus.subscribe(_on_event_bus_message)
    await event_bus.start()
    await ws_manager.start_control_listener()
    await supervisor.start()
    logger.info("intellitriage_started", env=settings.APP_ENV)
    try:
        yield
    finally:
        await supervisor.stop()
        await ws_manager.stop_control_listener()
        await event_bus.stop()
        await close_redis_client()
        await dispose_engine()
        logger.info("intellitriage_stopped")


_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def create_app() -> FastAPI:
    """Construct configured FastAPI ASGI application."""
    settings = get_settings()
    app = FastAPI(
        title="IntelliTriage API",
        version="0.1.0",
        description="DevOps Incident Triage, Alert Deduplication & Correlation Platform",
        debug=False,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None if settings.is_production else "/redoc",
        openapi_url=None if settings.is_production else "/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.ALLOWED_HOSTS)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Idempotency-Key",
            "X-Alert-Source",
            "X-Request-ID",
            "X-IntelliTriage-Signature",
            "X-IntelliTriage-Timestamp",
        ],
    )

    @app.middleware("http")
    async def request_context_and_security_headers(request: Request, call_next) -> Response:
        raw_req_id = (request.headers.get("X-Request-ID") or "").strip()
        req_id = raw_req_id if _SAFE_REQUEST_ID_RE.fullmatch(raw_req_id) else str(uuid.uuid4())
        token = request_id_ctx.set(req_id)
        try:
            response = await call_next(request)
        finally:
            request_id_ctx.reset(token)

        response.headers["X-Request-ID"] = req_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if settings.is_production:
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
        return response

    register_exception_handlers(app)
    app.include_router(health.router)
    app.include_router(api_v1_router, prefix=settings.API_V1_PREFIX)
    return app


app = create_app()
