"""Liveness, readiness, PostgreSQL round-trip verification, and Prometheus metrics endpoints."""

import asyncio
import uuid

from fastapi import APIRouter, Depends, Response, status
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_metrics_access, require_roles
from app.core.event_bus import event_bus
from app.core.redis_client import is_redis_configured, ping_redis
from app.db.session import get_db, get_session_factory
from app.models.system import FoundationCheck
from app.models.user import User
from app.schemas.common import HealthResponse

router = APIRouter(tags=["health"])


class DatabaseProbeResponse(BaseModel):
    status: str
    database: str
    record_id: str | None = None
    probe_key: str | None = None
    checked_at: str | None = None
    total_records: int = 0
    message: str


@router.get("/health/live", response_model=HealthResponse)
async def liveness() -> HealthResponse:
    """Confirm FastAPI event loop is responsive."""
    return HealthResponse(status="ok")


@router.get("/health/ready", response_model=HealthResponse)
async def readiness(response: Response) -> HealthResponse:
    """Verify PostgreSQL connectivity and LISTEN/NOTIFY bus status."""
    factory = get_session_factory()

    async def _ping_db() -> None:
        async with factory() as db:
            await db.execute(text("SELECT 1"))

    try:
        await asyncio.wait_for(_ping_db(), timeout=2.5)
        db_status = "ok"
    except Exception:
        db_status = "unavailable"
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    bus_status = "connected" if event_bus.is_connected else "reconnecting"
    if is_redis_configured():
        try:
            ok = await asyncio.wait_for(ping_redis(), timeout=2.5)
            redis_status = "ok" if ok else "unavailable"
        except Exception:
            redis_status = "unavailable"
        if redis_status != "ok":
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    else:
        redis_status = "disabled"

    overall = (
        "ok"
        if db_status == "ok" and redis_status in {"ok", "disabled"}
        else "degraded"
    )
    return HealthResponse(
        status=overall,
        database=db_status,
        event_bus=bus_status,
        redis=redis_status,
    )


@router.post("/health/db-test", response_model=DatabaseProbeResponse)
async def test_database_roundtrip(
    response: Response,
    _actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> DatabaseProbeResponse:
    """Save a FoundationCheck row to PostgreSQL and read it back in one verified flow."""
    probe_key = f"probe-{uuid.uuid4().hex[:12]}"
    try:
        record = FoundationCheck(
            probe_key=probe_key,
            status="ok",
            message="Foundation PostgreSQL write and read verified",
        )
        db.add(record)
        await db.commit()

        fetched_res = await db.execute(
            select(FoundationCheck).where(FoundationCheck.id == record.id)
        )
        fetched = fetched_res.scalar_one()
        total = int((await db.execute(select(func.count(FoundationCheck.id)))).scalar_one())

        return DatabaseProbeResponse(
            status="ok",
            database="connected",
            record_id=str(fetched.id),
            probe_key=fetched.probe_key,
            checked_at=fetched.checked_at.isoformat(),
            total_records=total,
            message=fetched.message,
        )
    except Exception as exc:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return DatabaseProbeResponse(
            status="error",
            database="unavailable",
            message=f"PostgreSQL persistence check failed: {type(exc).__name__}",
        )


@router.get("/metrics", include_in_schema=False)
async def prometheus_metrics(
    _auth: None = Depends(require_metrics_access),
) -> Response:
    """Expose Prometheus OpenMetrics endpoint for self-monitoring."""
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
