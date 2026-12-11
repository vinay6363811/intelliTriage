"""Incident management, timeline, merge/split, and triage action endpoints."""

import uuid
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantContext, get_client_ip, get_tenant_context, require_tenant_roles
from app.core.exceptions import NotFoundError
from app.db.session import get_db
from app.models.incident import Incident, IncidentTimeline
from app.schemas.common import PaginatedResponse
from app.schemas.incident import (
    IncidentAcknowledgeRequest,
    IncidentAssignRequest,
    IncidentCommentRequest,
    IncidentDetailOut,
    IncidentInvestigateRequest,
    IncidentMergeRequest,
    IncidentOut,
    IncidentResolveRequest,
    IncidentSplitRequest,
    IncidentTimelineOut,
)
from app.services.incident_service import (
    acknowledge_incident,
    add_timeline_comment,
    assign_incident,
    get_incident_detail,
    investigate_incident,
    list_incidents,
    merge_incidents,
    reopen_incident,
    resolve_incident,
    serialize_incident,
    serialize_incidents,
    split_incident,
)
from app.services.notification_service import dispatch_push_for_incident_background
from app.services.slack_service import dispatch_slack_for_incident_background

router = APIRouter(prefix="/incidents", tags=["incidents"])


def _normalize_multi(values: list[str] | None) -> list[str] | None:
    if not values:
        return None
    out: list[str] = []
    for v in values:
        out.extend(part.strip() for part in v.split(",") if part.strip())
    return out or None


@router.get("", response_model=PaginatedResponse[IncidentOut])
async def get_incidents(
    status: list[str] | None = Query(default=None),
    severity: list[str] | None = Query(default=None),
    service_id: uuid.UUID | None = Query(default=None),
    env: str | None = Query(default=None),
    assigned_to: uuid.UUID | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    updated_after: datetime | None = Query(default=None),
    sort_by: str = Query(default="priority_score"),
    sort_order: str = Query(default="desc", pattern="^(asc|desc)$"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[IncidentOut]:
    items, total = await list_incidents(
        db,
        organization_id=tenant.organization_id,
        status_filter=_normalize_multi(status),
        severity_filter=_normalize_multi(severity),
        service_id=service_id,
        env=env,
        assigned_to=assigned_to,
        search=q,
        updated_after=updated_after,
        sort_by=sort_by,
        sort_order=sort_order,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse(
        items=await serialize_incidents(db, items, organization_id=tenant.organization_id),
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{incident_id}", response_model=IncidentDetailOut)
async def get_incident(
    incident_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> IncidentDetailOut:
    return await get_incident_detail(db, incident_id, organization_id=tenant.organization_id)


@router.post("/{incident_id}/acknowledge", response_model=IncidentOut)
async def ack_incident(
    incident_id: uuid.UUID,
    request: Request,
    background_tasks: BackgroundTasks,
    payload: IncidentAcknowledgeRequest | None = None,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> IncidentOut:
    incident = await acknowledge_incident(
        db,
        organization_id=tenant.organization_id,
        incident_id=incident_id,
        actor=tenant.user,
        note=payload.note if payload else None,
        actor_ip=get_client_ip(request),
    )
    background_tasks.add_task(
        dispatch_slack_for_incident_background,
        incident.id,
        "acknowledged",
    )
    return await serialize_incident(db, incident, organization_id=tenant.organization_id)


@router.post("/{incident_id}/investigate", response_model=IncidentOut)
async def investigate_incident_route(
    incident_id: uuid.UUID,
    request: Request,
    payload: IncidentInvestigateRequest | None = None,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> IncidentOut:
    incident = await investigate_incident(
        db,
        organization_id=tenant.organization_id,
        incident_id=incident_id,
        actor=tenant.user,
        note=payload.note if payload else None,
        actor_ip=get_client_ip(request),
    )
    return await serialize_incident(db, incident, organization_id=tenant.organization_id)


@router.post("/{incident_id}/resolve", response_model=IncidentOut)
async def resolve_incident_route(
    incident_id: uuid.UUID,
    request: Request,
    background_tasks: BackgroundTasks,
    payload: IncidentResolveRequest | None = None,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> IncidentOut:
    incident = await resolve_incident(
        db,
        organization_id=tenant.organization_id,
        incident_id=incident_id,
        actor=tenant.user,
        resolution_note=payload.resolution_note if payload else None,
        actor_ip=get_client_ip(request),
    )
    background_tasks.add_task(
        dispatch_slack_for_incident_background,
        incident.id,
        "resolved",
    )
    background_tasks.add_task(
        dispatch_push_for_incident_background,
        incident.id,
        "resolved",
    )
    return await serialize_incident(db, incident, organization_id=tenant.organization_id)


@router.post("/{incident_id}/reopen", response_model=IncidentOut)
async def reopen_incident_route(
    incident_id: uuid.UUID,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> IncidentOut:
    incident = await reopen_incident(
        db,
        organization_id=tenant.organization_id,
        incident_id=incident_id,
        actor=tenant.user,
        actor_ip=get_client_ip(request),
    )
    return await serialize_incident(db, incident, organization_id=tenant.organization_id)


@router.post("/{incident_id}/assign", response_model=IncidentOut)
async def assign_incident_route(
    incident_id: uuid.UUID,
    payload: IncidentAssignRequest,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> IncidentOut:
    incident = await assign_incident(
        db,
        organization_id=tenant.organization_id,
        incident_id=incident_id,
        assignee_id=payload.assigned_to,
        actor=tenant.user,
        actor_ip=get_client_ip(request),
    )
    return await serialize_incident(db, incident, organization_id=tenant.organization_id)


@router.post("/{incident_id}/comments", response_model=IncidentTimelineOut)
async def add_comment_route(
    incident_id: uuid.UUID,
    payload: IncidentCommentRequest,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> IncidentTimelineOut:
    entry = await add_timeline_comment(
        db,
        organization_id=tenant.organization_id,
        incident_id=incident_id,
        actor=tenant.user,
        comment=payload.comment,
    )
    return IncidentTimelineOut.model_validate(entry)


@router.post("/{incident_id}/merge", response_model=IncidentOut)
async def merge_incidents_route(
    incident_id: uuid.UUID,
    payload: IncidentMergeRequest,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> IncidentOut:
    incident = await merge_incidents(
        db,
        organization_id=tenant.organization_id,
        target_incident_id=incident_id,
        source_incident_ids=payload.source_incident_ids,
        reason=payload.reason,
        actor=tenant.user,
        actor_ip=get_client_ip(request),
    )
    return await serialize_incident(db, incident, organization_id=tenant.organization_id)


@router.post("/{incident_id}/split", response_model=IncidentOut)
async def split_incident_route(
    incident_id: uuid.UUID,
    payload: IncidentSplitRequest,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> IncidentOut:
    incident = await split_incident(
        db,
        organization_id=tenant.organization_id,
        incident_id=incident_id,
        alert_ids=payload.alert_ids,
        new_title=payload.new_title,
        actor=tenant.user,
        actor_ip=get_client_ip(request),
    )
    return await serialize_incident(db, incident, organization_id=tenant.organization_id)


@router.get("/{incident_id}/timeline", response_model=list[IncidentTimelineOut])
async def get_timeline_route(
    incident_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> list[IncidentTimelineOut]:
    exists = (
        await db.execute(
            select(Incident.id).where(
                Incident.id == incident_id,
                Incident.organization_id == tenant.organization_id,
            )
        )
    ).scalar_one_or_none()
    if exists is None:
        raise NotFoundError("Incident not found")
    res = await db.execute(
        select(IncidentTimeline)
        .where(
            IncidentTimeline.incident_id == incident_id,
            IncidentTimeline.organization_id == tenant.organization_id,
        )
        .order_by(IncidentTimeline.created_at.asc())
    )
    return [IncidentTimelineOut.model_validate(row) for row in res.scalars().all()]
