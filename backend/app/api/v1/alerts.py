"""Alert webhook ingestion, explorer, and deduplication event history endpoints."""

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.api.deps import TenantContext, get_tenant_context, verify_webhook_request
from app.api.v1.webhooks import handle_webhook_bytes
from app.core.exceptions import NotFoundError
from app.db.session import get_db
from app.models.alert import Alert, AlertEvent
from app.schemas.alert import AlertEventOut, AlertOut
from app.schemas.common import PaginatedResponse
from app.schemas.webhook import IngestSummaryResponse
from app.services.incident_service import escape_like_pattern

router = APIRouter(prefix="/alerts", tags=["alerts"])


@router.post(
    "/webhook",
    response_model=IngestSummaryResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"description": "Idempotent replay, deduplicated repeat, or resolved alert"},
        201: {"description": "New alert(s) persisted and correlated"},
        400: {"description": "Malformed or empty JSON payload"},
        401: {"description": "Missing or invalid Bearer API key or HMAC signature"},
        409: {"description": "Idempotency-Key reused with mismatched payload"},
        422: {"description": "Missing fields, invalid timestamp, or schema failure"},
        503: {"description": "Database temporarily unavailable"},
    },
)
async def ingest_alert_webhook(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    raw_body: bytes = Depends(verify_webhook_request),
    db: AsyncSession = Depends(get_db),
) -> IngestSummaryResponse:
    """Unified alert webhook supporting Prometheus Alertmanager v4 and generic JSON alerts."""
    return await handle_webhook_bytes(
        raw_body=raw_body,
        request=request,
        response=response,
        background_tasks=background_tasks,
        db=db,
        force_prometheus=False,
    )


_ALERT_SORT_COLUMNS = {
    "last_seen_at": Alert.last_seen_at,
    "first_seen_at": Alert.first_seen_at,
    "occurrence_count": Alert.occurrence_count,
    "alert_name": Alert.alert_name,
    "severity": Alert.severity,
}


@router.get("", response_model=PaginatedResponse[AlertOut])
async def list_alerts(
    status_filter: str | None = Query(default=None, alias="status"),
    severity: str | None = Query(default=None),
    source: str | None = Query(default=None),
    service: str | None = Query(default=None),
    env: str | None = Query(default=None),
    incident_id: uuid.UUID | None = Query(default=None),
    alert_name: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    label: str | None = Query(default=None, description="key:value JSONB containment filter"),
    sort_by: str = Query(default="last_seen_at"),
    sort_order: str = Query(default="desc", pattern="^(asc|desc)$"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[AlertOut]:
    filters: list[ColumnElement[bool]] = [Alert.organization_id == tenant.organization_id]
    if status_filter:
        filters.append(Alert.status == status_filter)
    if severity:
        filters.append(Alert.severity == severity)
    if source:
        filters.append(Alert.source == source.strip().lower())
    if service:
        svc_clean = service.strip().lower()
        filters.append(
            or_(
                Alert.labels.contains({"service": svc_clean}),
                Alert.labels.contains({"app": svc_clean}),
            )
        )
    if env:
        env_clean = env.strip().lower()
        filters.append(
            or_(
                Alert.labels.contains({"env": env_clean}),
                Alert.labels.contains({"environment": env_clean}),
            )
        )
    if incident_id is not None:
        filters.append(Alert.incident_id == incident_id)
    if alert_name:
        filters.append(
            Alert.alert_name.ilike(f"%{escape_like_pattern(alert_name.strip())}%", escape="\\")
        )
    if q:
        term = f"%{escape_like_pattern(q.strip())}%"
        filters.append(
            or_(
                Alert.alert_name.ilike(term, escape="\\"),
                Alert.dedup_key.ilike(term, escape="\\"),
            )
        )
    if label and ":" in label:
        k, v = label.split(":", 1)
        filters.append(Alert.labels.contains({k.strip(): v.strip()}))

    total = int((await db.execute(select(func.count(Alert.id)).where(*filters))).scalar_one())
    sort_col = _ALERT_SORT_COLUMNS.get(sort_by, Alert.last_seen_at)
    order_expr = sort_col.asc() if sort_order == "asc" else sort_col.desc()
    stmt = (
        select(Alert)
        .where(*filters)
        .order_by(order_expr)
        .limit(limit)
        .offset(offset)
    )
    items = [AlertOut.model_validate(row) for row in (await db.execute(stmt)).scalars().all()]
    return PaginatedResponse(items=items, total=total, limit=limit, offset=offset)


@router.get("/{alert_id}", response_model=AlertOut)
async def get_alert(
    alert_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> AlertOut:
    res = await db.execute(
        select(Alert).where(
            Alert.id == alert_id,
            Alert.organization_id == tenant.organization_id,
        )
    )
    alert = res.scalar_one_or_none()
    if alert is None:
        raise NotFoundError("Alert not found")
    return AlertOut.model_validate(alert)


@router.get("/{alert_id}/events", response_model=list[AlertEventOut])
async def get_alert_events(
    alert_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> list[AlertEventOut]:
    alert_exists = (
        await db.execute(
            select(Alert.id).where(
                Alert.id == alert_id,
                Alert.organization_id == tenant.organization_id,
            )
        )
    ).scalar_one_or_none()
    if alert_exists is None:
        raise NotFoundError("Alert not found")

    res = await db.execute(
        select(AlertEvent)
        .where(
            AlertEvent.alert_id == alert_id,
            AlertEvent.organization_id == tenant.organization_id,
        )
        .order_by(AlertEvent.received_at.desc())
        .limit(100)
    )
    return [AlertEventOut.model_validate(row) for row in res.scalars().all()]
