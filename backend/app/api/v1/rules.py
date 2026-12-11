"""Correlation rules CRUD and dry-run evaluation endpoints."""

import uuid

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantContext, get_client_ip, get_tenant_context, require_tenant_roles
from app.core.config import get_settings
from app.db.session import get_db
from app.models.incident import Incident
from app.schemas.rules import (
    CorrelationDryRunRequest,
    CorrelationDryRunResponse,
    CorrelationRuleCreate,
    CorrelationRuleOut,
    CorrelationRuleUpdate,
)
from app.services.correlation_service import (
    create_correlation_rule,
    delete_correlation_rule,
    evaluate_correlation,
    list_correlation_rules,
    update_correlation_rule,
)
from app.services.deduplication_service import compute_dedup_key

router = APIRouter(prefix="/correlation-rules", tags=["correlation-rules"])


@router.get("", response_model=list[CorrelationRuleOut])
async def get_rules(
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> list[CorrelationRuleOut]:
    rules = await list_correlation_rules(db, organization_id=tenant.organization_id)
    return [CorrelationRuleOut.model_validate(r) for r in rules]


@router.post("", response_model=CorrelationRuleOut, status_code=status.HTTP_201_CREATED)
async def create_rule_route(
    payload: CorrelationRuleCreate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> CorrelationRuleOut:
    rule = await create_correlation_rule(
        db,
        payload,
        tenant.user.id,
        get_client_ip(request),
        organization_id=tenant.organization_id,
    )
    return CorrelationRuleOut.model_validate(rule)


@router.patch("/{rule_id}", response_model=CorrelationRuleOut)
async def update_rule_route(
    rule_id: uuid.UUID,
    payload: CorrelationRuleUpdate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> CorrelationRuleOut:
    rule = await update_correlation_rule(
        db,
        rule_id,
        payload,
        tenant.user.id,
        get_client_ip(request),
        organization_id=tenant.organization_id,
    )
    return CorrelationRuleOut.model_validate(rule)


@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule_route(
    rule_id: uuid.UUID,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> None:
    await delete_correlation_rule(
        db,
        rule_id,
        tenant.user.id,
        get_client_ip(request),
        organization_id=tenant.organization_id,
    )


@router.post("/dry-run", response_model=CorrelationDryRunResponse)
async def dry_run_correlation(
    payload: CorrelationDryRunRequest,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> CorrelationDryRunResponse:
    settings = get_settings()
    rules = await list_correlation_rules(db, organization_id=tenant.organization_id)
    decision = evaluate_correlation(
        payload.labels,
        rules,
        settings.CORRELATION_DEFAULT_WINDOW_SECONDS,
    )
    dedup_key = compute_dedup_key(
        payload.source,
        payload.labels,
        settings.DEDUP_IGNORED_LABELS,
    )
    inc_res = await db.execute(
        select(Incident.id)
        .where(Incident.organization_id == tenant.organization_id)
        .where(Incident.correlation_key == decision.correlation_key)
        .where(Incident.status.in_(["triggered", "acknowledged", "investigating"]))
        .limit(1)
    )
    existing_inc_id = inc_res.scalar_one_or_none()
    return CorrelationDryRunResponse(
        dedup_key=dedup_key,
        correlation_key=decision.correlation_key,
        matched_rule_id=decision.matched_rule_id,
        matched_rule_name=decision.matched_rule_name,
        time_window_seconds=decision.time_window_seconds,
        computed_severity=decision.computed_severity,
        existing_incident_id=existing_inc_id,
    )
