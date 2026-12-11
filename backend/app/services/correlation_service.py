"""Multi-signal incident correlation engine (service, dependencies, infra, labels, time)."""

import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.models.incident import CorrelationRule
from app.models.organization import LEGACY_ORG_ID
from app.models.service import Service
from app.schemas.rules import CorrelationRuleCreate, CorrelationRuleUpdate
from app.services.audit_service import record_audit_log
from app.services.deduplication_service import (
    alert_to_incident_severity,
    normalize_alert_severity,
)


@dataclass(frozen=True)
class CorrelationDecision:
    correlation_key: str
    matched_rule_id: uuid.UUID | None
    matched_rule_name: str | None
    time_window_seconds: int
    target_service_id: uuid.UUID | None
    computed_severity: str


@dataclass(frozen=True)
class IncidentCandidate:
    """Open incident metadata evaluated during time-window & dependency correlation."""

    id: uuid.UUID
    correlation_key: str
    service_slug: str | None
    env: str
    cluster: str
    infra_host: str | None
    last_alert_at: datetime
    first_triggered_at: datetime | None = None


def _distance_to_incident_window(incoming_time: datetime, cand: IncidentCandidate) -> float:
    """Return distance in seconds from incoming_time to the incident's [first, last] span."""
    first_ts = cand.first_triggered_at or cand.last_alert_at
    span_start = min(first_ts, cand.last_alert_at)
    span_end = max(first_ts, cand.last_alert_at)
    if span_start <= incoming_time <= span_end:
        return 0.0
    if incoming_time > span_end:
        return (incoming_time - span_end).total_seconds()
    return (span_start - incoming_time).total_seconds()


def _pick_best_candidate(
    incoming_time: datetime,
    candidates: list[IncidentCandidate],
) -> IncidentCandidate:
    return min(
        candidates,
        key=lambda c: (
            _distance_to_incident_window(incoming_time, c),
            -c.last_alert_at.timestamp(),
        ),
    )


@dataclass(frozen=True)
class CorrelationMatch:
    """Outcome of correlating an alert against open incidents."""

    incident_id: uuid.UUID | None
    decision: CorrelationDecision
    reason: str
    score: int


def _clamp_correlation_key(raw_key: str) -> str:
    """Ensure correlation_key always fits comfortably inside VARCHAR(255)."""
    if len(raw_key) <= 250:
        return raw_key
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:16]
    return f"{raw_key[:230]}#{digest}"


def matches_rule(labels: dict[str, str], match_labels: dict[str, Any]) -> bool:
    """Check if alert labels satisfy every matcher in rule.match_labels."""
    for key, expected in match_labels.items():
        actual = labels.get(key)
        if actual is None:
            return False
        exp_str = str(expected)
        if exp_str.startswith("regex:"):
            pattern = exp_str[len("regex:") :]
            try:
                if re.fullmatch(pattern, actual) is None:
                    return False
            except re.error:
                return False
        elif actual != exp_str:
            return False
    return True


def evaluate_correlation(
    labels: dict[str, str],
    rules: list[CorrelationRule],
    default_window_seconds: int,
) -> CorrelationDecision:
    """Determine deterministic correlation_key, window, and severity from rules or topology."""
    norm_alert_sev = normalize_alert_severity(labels.get("severity"))
    default_inc_sev = alert_to_incident_severity(norm_alert_sev)

    ordered_rules = sorted(
        (r for r in rules if r.is_enabled),
        key=lambda r: (r.priority, r.name),
    )

    for rule in ordered_rules:
        if matches_rule(labels, rule.match_labels):
            parts = [f"{k}={labels.get(k, '_')}" for k in rule.group_by_keys]
            raw_key = f"rule:{rule.id}:" + "|".join(parts)
            return CorrelationDecision(
                correlation_key=_clamp_correlation_key(raw_key),
                matched_rule_id=rule.id,
                matched_rule_name=rule.name,
                time_window_seconds=rule.time_window_seconds,
                target_service_id=rule.target_service_id,
                computed_severity=rule.severity_override or default_inc_sev,
            )

    env = (labels.get("env") or labels.get("environment") or "default").strip().lower()
    cluster = (labels.get("cluster") or labels.get("region") or "default").strip().lower()
    service = (labels.get("service") or labels.get("app") or "").strip().lower() or None
    if service:
        raw_key = f"default:{env}:{cluster}:svc={service}"
    else:
        group_entity = (labels.get("namespace") or labels.get("job") or "").strip().lower()
        if group_entity:
            raw_key = f"default:{env}:{cluster}:grp={group_entity}"
        else:
            host = (
                labels.get("node") or labels.get("host") or labels.get("instance") or "global"
            ).strip()
            alertname = labels.get("alertname", "unknown")
            raw_key = f"default:alert:{alertname}:{host}"

    return CorrelationDecision(
        correlation_key=_clamp_correlation_key(raw_key),
        matched_rule_id=None,
        matched_rule_name=None,
        time_window_seconds=default_window_seconds,
        target_service_id=None,
        computed_severity=default_inc_sev,
    )


def select_correlated_incident(
    *,
    labels: dict[str, str],
    alert_type: str,
    incoming_time: datetime,
    open_incidents: list[IncidentCandidate],
    dependency_edges: set[tuple[str, str]],
    rules: list[CorrelationRule],
    default_window_seconds: int,
) -> CorrelationMatch:
    """Evaluate open incidents for correlation without falsely grouping unrelated alerts.

    Matching precedence inside the configured `time_window_seconds`:
    1. Exact `correlation_key` (custom rule or common service + env/cluster).
    2. Direct service dependency edge (`dependency_edges` contains `(svc, inc_svc)` or
       `(inc_svc, svc)`) within the same `env` and `cluster`.
    3. Shared physical infrastructure host (`node` or `host`) within the same `env`
       when no distinct unrelated service boundary blocks correlation.
    """
    decision = evaluate_correlation(labels, rules, default_window_seconds)
    window = decision.time_window_seconds

    env = (labels.get("env") or labels.get("environment") or "default").strip().lower()
    cluster = (labels.get("cluster") or labels.get("region") or "default").strip().lower()
    service_slug = (labels.get("service") or labels.get("app") or "").strip().lower() or None
    infra_host = (labels.get("node") or labels.get("host") or "").strip().lower() or None

    within_window = [
        cand
        for cand in open_incidents
        if _distance_to_incident_window(incoming_time, cand) <= window
    ]

    # 1. Exact correlation key match (common service / rule / common namespace)
    direct_matches = [c for c in within_window if c.correlation_key == decision.correlation_key]
    if direct_matches:
        best = _pick_best_candidate(incoming_time, direct_matches)
        reason = (
            f"rule:{decision.matched_rule_name}"
            if decision.matched_rule_name
            else f"common_service:{service_slug}"
            if service_slug
            else f"correlation_key:{alert_type}"
        )
        return CorrelationMatch(
            incident_id=best.id,
            decision=decision,
            reason=reason,
            score=95,
        )

    # 2. Service dependency match (upstream/downstream cascading symptoms in same env/cluster)
    if service_slug and dependency_edges:
        dep_matches = [
            c
            for c in within_window
            if c.service_slug
            and c.env.strip().lower() == env
            and c.cluster.strip().lower() == cluster
            and (
                (service_slug, c.service_slug) in dependency_edges
                or (c.service_slug, service_slug) in dependency_edges
            )
        ]
        if dep_matches:
            best = _pick_best_candidate(incoming_time, dep_matches)
            return CorrelationMatch(
                incident_id=best.id,
                decision=decision,
                reason=f"service_dependency:{service_slug}<->{best.service_slug}",
                score=85,
            )

    # 3. Shared host/node infrastructure match (same host & env, e.g. node CPU + pod memory)
    if infra_host:
        infra_matches = [
            c
            for c in within_window
            if c.infra_host == infra_host
            and c.env.strip().lower() == env
            and c.cluster.strip().lower() == cluster
        ]
        if infra_matches:
            best = _pick_best_candidate(incoming_time, infra_matches)
            return CorrelationMatch(
                incident_id=best.id,
                decision=decision,
                reason=f"common_infrastructure:host={infra_host}",
                score=80,
            )

    # Unrelated services or outside correlation time window -> create separate incident
    initial_reason = (
        f"new_incident:{service_slug}:{alert_type}"
        if service_slug
        else f"new_incident:{alert_type}"
    )
    return CorrelationMatch(
        incident_id=None,
        decision=decision,
        reason=initial_reason,
        score=100,
    )


async def list_correlation_rules(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> list[CorrelationRule]:
    res = await db.execute(
        select(CorrelationRule)
        .where(CorrelationRule.organization_id == organization_id)
        .order_by(CorrelationRule.priority.asc(), CorrelationRule.name.asc())
    )
    return list(res.scalars().all())


async def create_correlation_rule(
    db: AsyncSession,
    payload: CorrelationRuleCreate,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> CorrelationRule:
    existing = await db.execute(
        select(CorrelationRule)
        .where(CorrelationRule.organization_id == organization_id)
        .where(CorrelationRule.name == payload.name.strip())
    )
    if existing.scalar_one_or_none() is not None:
        raise ConflictError(f"Correlation rule '{payload.name}' already exists")

    if payload.target_service_id is not None:
        svc = await db.execute(
            select(Service)
            .where(Service.id == payload.target_service_id)
            .where(Service.organization_id == organization_id)
        )
        if svc.scalar_one_or_none() is None:
            raise NotFoundError("Target service not found")

    rule = CorrelationRule(
        organization_id=organization_id,
        name=payload.name.strip(),
        description=payload.description,
        priority=payload.priority,
        is_enabled=payload.is_enabled,
        match_labels=payload.match_labels,
        group_by_keys=payload.group_by_keys,
        time_window_seconds=payload.time_window_seconds,
        target_service_id=payload.target_service_id,
        severity_override=payload.severity_override,
    )
    db.add(rule)
    await db.flush()
    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="correlation_rule.created",
        resource_type="correlation_rule",
        resource_id=str(rule.id),
        changes={"name": rule.name, "priority": rule.priority},
        organization_id=organization_id,
    )
    await db.commit()
    await db.refresh(rule)
    return rule


async def update_correlation_rule(
    db: AsyncSession,
    rule_id: uuid.UUID,
    payload: CorrelationRuleUpdate,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> CorrelationRule:
    res = await db.execute(
        select(CorrelationRule)
        .where(CorrelationRule.id == rule_id)
        .where(CorrelationRule.organization_id == organization_id)
    )
    rule = res.scalar_one_or_none()
    if rule is None:
        raise NotFoundError("Correlation rule not found")

    updates = payload.model_dump(exclude_unset=True)
    if updates.get("target_service_id") is not None:
        svc = await db.execute(
            select(Service)
            .where(Service.id == updates["target_service_id"])
            .where(Service.organization_id == organization_id)
        )
        if svc.scalar_one_or_none() is None:
            raise NotFoundError("Target service not found")

    for field, value in updates.items():
        setattr(rule, field, value)

    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="correlation_rule.updated",
        resource_type="correlation_rule",
        resource_id=str(rule.id),
        changes=payload.model_dump(exclude_unset=True, mode="json"),
        organization_id=organization_id,
    )
    await db.commit()
    await db.refresh(rule)
    return rule


async def delete_correlation_rule(
    db: AsyncSession,
    rule_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> None:
    res = await db.execute(
        select(CorrelationRule)
        .where(CorrelationRule.id == rule_id)
        .where(CorrelationRule.organization_id == organization_id)
    )
    rule = res.scalar_one_or_none()
    if rule is None:
        raise NotFoundError("Correlation rule not found")

    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="correlation_rule.deleted",
        resource_type="correlation_rule",
        resource_id=str(rule.id),
        changes={"name": rule.name},
        organization_id=organization_id,
    )
    await db.delete(rule)
    await db.commit()
