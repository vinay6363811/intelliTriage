"""Correlation rules CRUD and dry-run evaluation endpoints."""

import uuid

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_client_ip, get_current_user, require_roles
from app.core.config import get_settings
from app.db.session import get_db
from app.models.incident import Incident
from app.models.user import User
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
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[CorrelationRuleOut]:
    rules = await list_correlation_rules(db)
    return [CorrelationRuleOut.model_validate(r) for r in rules]


@router.post("", response_model=CorrelationRuleOut, status_code=status.HTTP_201_CREATED)
async def create_rule_route(
    payload: CorrelationRuleCreate,
    request: Request,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> CorrelationRuleOut:
    rule = await create_correlation_rule(db, payload, actor.id, get_client_ip(request))
    return CorrelationRuleOut.model_validate(rule)


@router.patch("/{rule_id}", response_model=CorrelationRuleOut)
async def update_rule_route(
    rule_id: uuid.UUID,
    payload: CorrelationRuleUpdate,
    request: Request,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> CorrelationRuleOut:
    rule = await update_correlation_rule(db, rule_id, payload, actor.id, get_client_ip(request))
    return CorrelationRuleOut.model_validate(rule)


@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule_route(
    rule_id: uuid.UUID,
    request: Request,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> None:
    await delete_correlation_rule(db, rule_id, actor.id, get_client_ip(request))


@router.post("/dry-run", response_model=CorrelationDryRunResponse)
async def dry_run_correlation(
    payload: CorrelationDryRunRequest,
    _actor: User = Depends(require_roles("admin", "responder")),
    db: AsyncSession = Depends(get_db),
) -> CorrelationDryRunResponse:
    settings = get_settings()
    rules = await list_correlation_rules(db)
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
