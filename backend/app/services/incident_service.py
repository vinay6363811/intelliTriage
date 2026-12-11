"""Incident triage state machine, timeline, merge/split, and query services."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.sql.elements import ColumnElement

from app.core.event_bus import event_bus
from app.core.exceptions import ConflictError, InvalidStateTransitionError, NotFoundError
from app.models.alert import Alert
from app.models.incident import Incident, IncidentAlert, IncidentTimeline
from app.models.organization import LEGACY_ORG_ID, OrganizationMembership
from app.models.service import Service
from app.models.user import User
from app.schemas.incident import (
    IncidentAlertLinkOut,
    IncidentDetailOut,
    IncidentOut,
    RootCauseHypothesisOut,
)
from app.services.audit_service import record_audit_log
from app.services.deduplication_service import (
    infer_alert_type,
    priority_score_for_severity,
    severity_rank,
)

ACTIVE_STATUSES = {"triggered", "acknowledged", "investigating"}


def escape_like_pattern(value: str) -> str:
    """Escape SQL LIKE metacharacters so user search terms match literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

_SORT_COLUMNS = {
    "last_alert_at": Incident.last_alert_at,
    "updated_at": Incident.updated_at,
    "first_triggered_at": Incident.first_triggered_at,
    "priority_score": Incident.priority_score,
    "alert_count": Incident.alert_count,
    "incident_number": Incident.incident_number,
    "severity": Incident.priority_score,
}


def _populate_incident_metadata(
    out: IncidentOut,
    inc: Incident,
    service_by_id: dict[uuid.UUID, Service],
    service_by_slug: dict[str, Service],
    extra_alerts: list[Alert] | None = None,
) -> IncidentOut:
    meta = inc.metadata_json if isinstance(inc.metadata_json, dict) else {}
    svc = service_by_id.get(inc.service_id) if inc.service_id else None
    meta_svc = meta.get("service") if isinstance(meta.get("service"), str) else None
    if svc is None and meta_svc:
        svc = service_by_slug.get(meta_svc.strip().lower())

    out.service_slug = svc.slug if svc else meta_svc
    out.service_name = svc.name if svc else meta_svc
    env_val = str(meta.get("env") or "").strip().lower()
    out.environment = env_val if (env_val and env_val != "default") else None

    affected: list[str] = []
    if out.service_slug:
        affected.append(out.service_slug)
    if extra_alerts:
        for alert in extra_alerts:
            lbl = alert.labels if isinstance(alert.labels, dict) else {}
            s_val = str(lbl.get("service") or lbl.get("app") or "").strip().lower()
            if s_val and s_val not in affected:
                affected.append(s_val)
            if out.environment is None:
                a_env = str(lbl.get("env") or lbl.get("environment") or "").strip().lower()
                if a_env and a_env != "default":
                    out.environment = a_env
    out.affected_services = affected
    return out


async def serialize_incidents(
    db: AsyncSession,
    items: list[Incident],
    *,
    organization_id: uuid.UUID | None = None,
) -> list[IncidentOut]:
    """Attach service name/slug and environment metadata cleanly without N+1 queries."""
    if not items:
        return []
    if organization_id is not None:
        svc_stmt = select(Service).where(Service.organization_id == organization_id)
    else:
        org_ids = {getattr(inc, "organization_id", None) for inc in items}
        clean_org_ids = [oid for oid in org_ids if oid is not None]
        svc_stmt = (
            select(Service).where(Service.organization_id.in_(clean_org_ids))
            if clean_org_ids
            else select(Service)
        )
    services = list((await db.execute(svc_stmt)).scalars().all())
    by_id = {s.id: s for s in services}
    by_slug = {s.slug: s for s in services}
    return [
        _populate_incident_metadata(IncidentOut.model_validate(inc), inc, by_id, by_slug)
        for inc in items
    ]


async def serialize_incident(
    db: AsyncSession,
    inc: Incident,
    *,
    organization_id: uuid.UUID | None = None,
) -> IncidentOut:
    return (
        await serialize_incidents(
            db,
            [inc],
            organization_id=organization_id or getattr(inc, "organization_id", None),
        )
    )[0]


async def _fetch_incident_for_update(
    db: AsyncSession,
    incident_id: uuid.UUID,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> Incident:
    res = await db.execute(
        select(Incident)
        .where(Incident.id == incident_id, Incident.organization_id == organization_id)
        .with_for_update()
    )
    incident = res.scalar_one_or_none()
    if incident is None:
        raise NotFoundError("Incident not found")
    return incident


async def list_incidents(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    status_filter: list[str] | None = None,
    severity_filter: list[str] | None = None,
    service_id: uuid.UUID | None = None,
    env: str | None = None,
    assigned_to: uuid.UUID | None = None,
    search: str | None = None,
    updated_after: datetime | None = None,
    sort_by: str = "priority_score",
    sort_order: str = "desc",
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Incident], int]:
    """Query filtered incidents with configurable sort order and pagination."""
    filters: list[ColumnElement[bool]] = [Incident.organization_id == organization_id]
    if status_filter:
        filters.append(Incident.status.in_(status_filter))
    if severity_filter:
        filters.append(Incident.severity.in_(severity_filter))
    if service_id is not None:
        filters.append(Incident.service_id == service_id)
    if env:
        filters.append(Incident.metadata_json.contains({"env": env.strip().lower()}))
    if assigned_to is not None:
        filters.append(Incident.assigned_to == assigned_to)
    if updated_after is not None:
        filters.append(Incident.updated_at >= updated_after)
    if search:
        term = f"%{escape_like_pattern(search.strip())}%"
        filters.append(
            or_(
                Incident.title.ilike(term, escape="\\"),
                Incident.summary.ilike(term, escape="\\"),
                Incident.correlation_key.ilike(term, escape="\\"),
            )
        )

    count_stmt = select(func.count(Incident.id)).where(*filters)
    total = int((await db.execute(count_stmt)).scalar_one())

    primary_col = _SORT_COLUMNS.get(sort_by, Incident.priority_score)
    order_expr = primary_col.asc() if sort_order == "asc" else primary_col.desc()
    stmt = (
        select(Incident)
        .where(*filters)
        .order_by(order_expr, Incident.last_alert_at.desc())
        .limit(limit)
        .offset(offset)
    )
    items = list((await db.execute(stmt)).scalars().all())
    return items, total


def build_root_cause_hypotheses(
    incident: Incident,
    links: list[IncidentAlert],
) -> list[RootCauseHypothesisOut]:
    """Derive explainable root-cause hypotheses strictly from real correlated alerts."""
    alerts = list(incident.alerts)
    if not alerts:
        return []

    hypotheses: list[RootCauseHypothesisOut] = []
    ordered_by_time = sorted(alerts, key=lambda a: a.first_seen_at)
    earliest = ordered_by_time[0]
    earliest_svc = earliest.labels.get("service") or earliest.labels.get("job") or "target"

    dep_links = [lk for lk in links if lk.correlation_reason.startswith("service_dependency:")]
    if dep_links:
        dep_desc = dep_links[0].correlation_reason.split(":", 1)[1]
        hypotheses.append(
            RootCauseHypothesisOut(
                title=f"Cascading Dependency Impact ({dep_desc})",
                confidence=0.88,
                category="service_dependency",
                evidence=[
                    f"Initial alert '{earliest.alert_name}' fired on {earliest_svc} at "
                    f"{earliest.first_seen_at.isoformat()}",
                    f"Correlated downstream symptoms via {dep_desc}",
                ],
                recommended_action=(
                    f"Stabilize upstream service '{earliest_svc}' first; verify health and "
                    "connection pools before restarting downstream consumers."
                ),
            )
        )

    alert_types = {infer_alert_type(a.alert_name, a.labels) for a in alerts}
    if len(alert_types & {"cpu", "memory", "disk", "database"}) >= 2:
        hypotheses.append(
            RootCauseHypothesisOut(
                title=f"Resource Exhaustion Cascade on {earliest_svc}",
                confidence=0.82,
                category="infrastructure_saturation",
                evidence=[
                    f"Multiple correlated resource signals observed: "
                    f"{', '.join(sorted(alert_types))}",
                    f"Affected {len(alerts)} distinct alert signature(s)",
                ],
                recommended_action=(
                    "Inspect host/pod CPU, memory pressure, and DB pool saturation; "
                    "consider scaling replicas or shedding non-critical load."
                ),
            )
        )

    noisy = [a for a in alerts if a.occurrence_count >= 5]
    if noisy:
        top = max(noisy, key=lambda a: a.occurrence_count)
        hypotheses.append(
            RootCauseHypothesisOut(
                title=f"Sustained Failure Loop: {top.alert_name}",
                confidence=0.76,
                category="persistent_fault",
                evidence=[
                    f"Alert repeated {top.occurrence_count} times since "
                    f"{top.first_seen_at.isoformat()}",
                ],
                recommended_action=(
                    "Inspect recent deployments or config changes around "
                    f"{top.first_seen_at.isoformat()} and check linked runbooks."
                ),
            )
        )

    if any(a.is_flapping for a in alerts):
        hypotheses.append(
            RootCauseHypothesisOut(
                title="Threshold Oscillation / Flapping Health Checks",
                confidence=0.71,
                category="flapping",
                evidence=["At least one alert resolved and re-fired inside the flap window"],
                recommended_action=(
                    "Verify readiness probe stability and check for intermittent network/GC pauses."
                ),
            )
        )

    if not hypotheses:
        hypotheses.append(
            RootCauseHypothesisOut(
                title=f"Primary Trigger: {earliest.alert_name} ({earliest_svc})",
                confidence=0.68,
                category="primary_symptom",
                evidence=[
                    f"Earliest firing signal detected at {earliest.first_seen_at.isoformat()}",
                    f"Severity: {earliest.severity}",
                ],
                recommended_action=(
                    "Review alert labels, annotations, and runbook links for "
                    f"'{earliest.alert_name}'."
                ),
            )
        )

    return hypotheses


async def get_incident_detail(
    db: AsyncSession,
    incident_id: uuid.UUID,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> IncidentDetailOut:
    stmt = (
        select(Incident)
        .where(Incident.id == incident_id, Incident.organization_id == organization_id)
        .options(
            selectinload(Incident.alerts),
            selectinload(Incident.timeline_entries),
        )
    )
    res = await db.execute(stmt)
    incident = res.scalar_one_or_none()
    if incident is None:
        raise NotFoundError("Incident not found")

    links_res = await db.execute(
        select(IncidentAlert)
        .where(
            IncidentAlert.incident_id == incident.id,
            IncidentAlert.organization_id == organization_id,
        )
        .order_by(IncidentAlert.linked_at.asc())
    )
    links = list(links_res.scalars().all())
    hypotheses = build_root_cause_hypotheses(incident, links)

    detail = IncidentDetailOut.model_validate(incident)
    services = list(
        (await db.execute(select(Service).where(Service.organization_id == organization_id)))
        .scalars()
        .all()
    )
    by_id = {s.id: s for s in services}
    by_slug = {s.slug: s for s in services}
    _populate_incident_metadata(
        detail,
        incident,
        by_id,
        by_slug,
        extra_alerts=list(incident.alerts),
    )
    detail.correlation_links = [IncidentAlertLinkOut.model_validate(lk) for lk in links]
    detail.root_cause_hypotheses = hypotheses
    return detail


async def investigate_incident(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    incident_id: uuid.UUID,
    actor: User,
    note: str | None,
    actor_ip: str | None,
) -> Incident:
    incident = await _fetch_incident_for_update(db, incident_id, organization_id=organization_id)
    if incident.status == "resolved":
        raise InvalidStateTransitionError("Reopen resolved incident before investigating")

    now = datetime.now(UTC)
    if incident.acknowledged_at is None:
        incident.acknowledged_at = now
        incident.acknowledged_by = actor.id
    if incident.assigned_to is None:
        incident.assigned_to = actor.id
    incident.status = "investigating"
    incident.next_escalation_at = None

    db.add(
        IncidentTimeline(
            organization_id=organization_id,
            incident_id=incident.id,
            actor_user_id=actor.id,
            actor_type="user",
            action="investigating",
            comment=note.strip() if note else None,
            details={"investigated_by": actor.email},
        )
    )
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor.id,
        actor_ip=actor_ip,
        action="incident.investigating",
        resource_type="incident",
        resource_id=str(incident.id),
    )
    await event_bus.publish_in_tx(
        db,
        "incident.updated",
        {
            "organization_id": str(organization_id),
            "id": str(incident.id),
            "incident_id": str(incident.id),
            "status": incident.status,
            "severity": incident.severity,
            "service_id": str(incident.service_id) if incident.service_id else None,
        },
    )
    if incident.service_id is not None:
        await event_bus.publish_in_tx(
            db,
            "service.health.updated",
            {
                "organization_id": str(organization_id),
                "service_id": str(incident.service_id),
                "incident_id": str(incident.id),
                "severity": incident.severity,
                "status": incident.status,
            },
        )
    await db.commit()
    await db.refresh(incident)
    return incident


async def acknowledge_incident(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    incident_id: uuid.UUID,
    actor: User,
    note: str | None,
    actor_ip: str | None,
) -> Incident:
    incident = await _fetch_incident_for_update(db, incident_id, organization_id=organization_id)
    if incident.status == "resolved":
        raise InvalidStateTransitionError("Cannot acknowledge an already resolved incident")

    now = datetime.now(UTC)
    if incident.status == "triggered":
        incident.status = "acknowledged"
        incident.acknowledged_at = now
        incident.acknowledged_by = actor.id
        incident.next_escalation_at = None
        if incident.assigned_to is None:
            incident.assigned_to = actor.id

    db.add(
        IncidentTimeline(
            organization_id=organization_id,
            incident_id=incident.id,
            actor_user_id=actor.id,
            actor_type="user",
            action="acknowledged",
            comment=note.strip() if note else None,
            details={"acknowledged_by": actor.email},
        )
    )
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor.id,
        actor_ip=actor_ip,
        action="incident.acknowledged",
        resource_type="incident",
        resource_id=str(incident.id),
    )
    await event_bus.publish_in_tx(
        db,
        "incident.acknowledged",
        {
            "organization_id": str(organization_id),
            "id": str(incident.id),
            "incident_id": str(incident.id),
            "status": incident.status,
            "severity": incident.severity,
            "acknowledged_by": str(actor.id),
            "service_id": str(incident.service_id) if incident.service_id else None,
        },
    )
    if incident.service_id is not None:
        await event_bus.publish_in_tx(
            db,
            "service.health.updated",
            {
                "organization_id": str(organization_id),
                "service_id": str(incident.service_id),
                "incident_id": str(incident.id),
                "severity": incident.severity,
                "status": incident.status,
            },
        )
    await db.commit()
    await db.refresh(incident)
    return incident


async def resolve_incident(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    incident_id: uuid.UUID,
    actor: User,
    resolution_note: str | None,
    actor_ip: str | None,
) -> Incident:
    incident = await _fetch_incident_for_update(db, incident_id, organization_id=organization_id)
    if incident.status == "resolved":
        return incident

    had_firing = incident.firing_alert_count > 0
    now = datetime.now(UTC)
    incident.status = "resolved"
    incident.resolved_at = now
    incident.resolved_by = actor.id
    incident.auto_resolve_at = None
    incident.next_escalation_at = None
    incident.firing_alert_count = 0

    await db.execute(
        update(Alert)
        .where(Alert.incident_id == incident.id, Alert.organization_id == organization_id)
        .where(Alert.status == "firing")
        .values(status="resolved", ends_at=now)
    )

    db.add(
        IncidentTimeline(
            organization_id=organization_id,
            incident_id=incident.id,
            actor_user_id=actor.id,
            actor_type="user",
            action="resolved",
            comment=resolution_note.strip() if resolution_note else None,
            details={"resolved_by": actor.email},
        )
    )
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor.id,
        actor_ip=actor_ip,
        action="incident.resolved",
        resource_type="incident",
        resource_id=str(incident.id),
    )
    await event_bus.publish_in_tx(
        db,
        "incident.resolved",
        {
            "organization_id": str(organization_id),
            "id": str(incident.id),
            "incident_id": str(incident.id),
            "status": incident.status,
            "severity": incident.severity,
            "resolved_by": str(actor.id),
            "service_id": str(incident.service_id) if incident.service_id else None,
        },
    )
    if had_firing:
        await event_bus.publish_in_tx(
            db,
            "alert.updated",
            {
                "organization_id": str(organization_id),
                "incident_id": str(incident.id),
                "status": "resolved",
                "severity": incident.severity,
                "service_id": str(incident.service_id) if incident.service_id else None,
            },
        )
    if incident.service_id is not None:
        await event_bus.publish_in_tx(
            db,
            "service.health.updated",
            {
                "organization_id": str(organization_id),
                "service_id": str(incident.service_id),
                "incident_id": str(incident.id),
                "severity": incident.severity,
                "status": incident.status,
                "firing_alert_count": 0,
            },
        )
    await db.commit()
    await db.refresh(incident)
    return incident


async def reopen_incident(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    incident_id: uuid.UUID,
    actor: User,
    actor_ip: str | None,
) -> Incident:
    incident = await _fetch_incident_for_update(db, incident_id, organization_id=organization_id)
    if incident.status in ACTIVE_STATUSES:
        return incident

    conflict = await db.execute(
        select(Incident.id)
        .where(Incident.organization_id == organization_id)
        .where(Incident.correlation_key == incident.correlation_key)
        .where(Incident.status.in_(list(ACTIVE_STATUSES)))
        .where(Incident.id != incident.id)
    )
    if conflict.scalar_one_or_none() is not None:
        raise ConflictError(
            "Another active incident already owns this correlation key; merge instead."
        )

    incident.status = "investigating"
    incident.resolved_at = None
    incident.resolved_by = None
    incident.auto_resolve_at = None
    incident.next_escalation_at = None

    db.add(
        IncidentTimeline(
            organization_id=organization_id,
            incident_id=incident.id,
            actor_user_id=actor.id,
            actor_type="user",
            action="reopened",
            details={"reopened_by": actor.email},
        )
    )
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor.id,
        actor_ip=actor_ip,
        action="incident.reopened",
        resource_type="incident",
        resource_id=str(incident.id),
    )
    await event_bus.publish_in_tx(
        db,
        "incident.updated",
        {
            "organization_id": str(organization_id),
            "id": str(incident.id),
            "incident_id": str(incident.id),
            "status": incident.status,
            "severity": incident.severity,
            "service_id": str(incident.service_id) if incident.service_id else None,
        },
    )
    if incident.service_id is not None:
        await event_bus.publish_in_tx(
            db,
            "service.health.updated",
            {
                "organization_id": str(organization_id),
                "service_id": str(incident.service_id),
                "incident_id": str(incident.id),
                "severity": incident.severity,
                "status": incident.status,
            },
        )
    await db.commit()
    await db.refresh(incident)
    return incident


async def assign_incident(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    incident_id: uuid.UUID,
    assignee_id: uuid.UUID | None,
    actor: User,
    actor_ip: str | None,
) -> Incident:
    incident = await _fetch_incident_for_update(db, incident_id, organization_id=organization_id)
    assignee_email: str | None = None
    if assignee_id is not None:
        user_res = await db.execute(
            select(User)
            .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
            .where(
                User.id == assignee_id,
                User.is_active.is_(True),
                OrganizationMembership.organization_id == organization_id,
                OrganizationMembership.is_active.is_(True),
            )
        )
        target = user_res.scalar_one_or_none()
        if target is None:
            raise NotFoundError("Assignee user not found")
        assignee_email = target.email

    incident.assigned_to = assignee_id
    db.add(
        IncidentTimeline(
            organization_id=organization_id,
            incident_id=incident.id,
            actor_user_id=actor.id,
            actor_type="user",
            action="assigned",
            details={
                "assigned_to": str(assignee_id) if assignee_id else None,
                "email": assignee_email,
            },
        )
    )
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor.id,
        actor_ip=actor_ip,
        action="incident.assigned",
        resource_type="incident",
        resource_id=str(incident.id),
        changes={"assigned_to": str(assignee_id) if assignee_id else None},
    )
    await event_bus.publish_in_tx(
        db,
        "incident.updated",
        {
            "organization_id": str(organization_id),
            "id": str(incident.id),
            "incident_id": str(incident.id),
            "assigned_to": str(assignee_id) if assignee_id else None,
            "severity": incident.severity,
        },
    )
    await db.commit()
    await db.refresh(incident)
    return incident


async def add_timeline_comment(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    incident_id: uuid.UUID,
    actor: User,
    comment: str,
) -> IncidentTimeline:
    incident = await _fetch_incident_for_update(db, incident_id, organization_id=organization_id)
    entry = IncidentTimeline(
        organization_id=organization_id,
        incident_id=incident.id,
        actor_user_id=actor.id,
        actor_type="user",
        action="commented",
        comment=comment.strip(),
        details={"author_name": actor.full_name, "author_email": actor.email},
    )
    db.add(entry)
    await db.flush()
    await event_bus.publish_in_tx(
        db,
        "timeline.added",
        {
            "organization_id": str(organization_id),
            "incident_id": str(incident.id),
            "timeline_id": str(entry.id),
            "actor_email": actor.email,
            "severity": incident.severity,
        },
    )
    await db.commit()
    await db.refresh(entry)
    return entry


async def merge_incidents(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    target_incident_id: uuid.UUID,
    source_incident_ids: list[uuid.UUID],
    reason: str | None,
    actor: User,
    actor_ip: str | None,
) -> Incident:
    clean_sources = [sid for sid in dict.fromkeys(source_incident_ids) if sid != target_incident_id]
    if not clean_sources:
        raise ConflictError("Select at least one distinct source incident to merge")

    # Lock in sorted UUID order to prevent deadlocks
    all_ids = sorted([target_incident_id, *clean_sources])
    locked: dict[uuid.UUID, Incident] = {}
    for inc_id in all_ids:
        locked[inc_id] = await _fetch_incident_for_update(
            db, inc_id, organization_id=organization_id
        )

    target = locked[target_incident_id]
    if target.status == "resolved":
        raise InvalidStateTransitionError("Cannot merge incidents into an already resolved target")

    now = datetime.now(UTC)
    for sid in clean_sources:
        source = locked[sid]
        await db.execute(
            update(Alert)
            .where(Alert.incident_id == sid, Alert.organization_id == organization_id)
            .values(incident_id=target.id)
        )
        target.alert_count += source.alert_count
        target.firing_alert_count += source.firing_alert_count
        if source.last_alert_at > target.last_alert_at:
            target.last_alert_at = source.last_alert_at
        if severity_rank(source.severity) > severity_rank(target.severity):
            target.severity = source.severity
            target.priority_score = priority_score_for_severity(target.severity)

        source.status = "resolved"
        source.resolved_at = now
        source.resolved_by = actor.id
        source.firing_alert_count = 0
        source.alert_count = 0
        db.add(
            IncidentTimeline(
                organization_id=organization_id,
                incident_id=source.id,
                actor_user_id=actor.id,
                actor_type="user",
                action="merged",
                comment=reason,
                details={"merged_into_incident_id": str(target.id)},
            )
        )

    db.add(
        IncidentTimeline(
            organization_id=organization_id,
            incident_id=target.id,
            actor_user_id=actor.id,
            actor_type="user",
            action="merged",
            comment=reason,
            details={"merged_from": [str(sid) for sid in clean_sources]},
        )
    )
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor.id,
        actor_ip=actor_ip,
        action="incident.merged",
        resource_type="incident",
        resource_id=str(target.id),
        changes={"source_incident_ids": [str(sid) for sid in clean_sources]},
    )
    await event_bus.publish_in_tx(
        db,
        "incident.updated",
        {
            "organization_id": str(organization_id),
            "id": str(target.id),
            "incident_id": str(target.id),
            "severity": target.severity,
            "service_id": str(target.service_id) if target.service_id else None,
        },
    )
    if target.service_id:
        await event_bus.publish_in_tx(
            db,
            "service.health.updated",
            {
                "organization_id": str(organization_id),
                "service_id": str(target.service_id),
                "incident_id": str(target.id),
                "severity": target.severity,
                "status": target.status,
            },
        )
    await db.commit()
    await db.refresh(target)
    return target


async def split_incident(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    incident_id: uuid.UUID,
    alert_ids: list[uuid.UUID],
    new_title: str | None,
    actor: User,
    actor_ip: str | None,
) -> Incident:
    source = await _fetch_incident_for_update(db, incident_id, organization_id=organization_id)
    alerts_res = await db.execute(
        select(Alert)
        .where(Alert.incident_id == source.id, Alert.organization_id == organization_id)
        .where(Alert.id.in_(alert_ids))
        .with_for_update()
    )
    alerts_to_move = list(alerts_res.scalars().all())
    if not alerts_to_move:
        raise NotFoundError("No matching alerts found on source incident")

    firing_moved = sum(1 for a in alerts_to_move if a.status == "firing")
    now = datetime.now(UTC)

    split_inc = Incident(
        organization_id=organization_id,
        title=new_title.strip() if new_title else f"Split: {alerts_to_move[0].alert_name}",
        summary=f"Split from incident #{source.incident_number}",
        correlation_key=f"split:{uuid.uuid4()}",
        status="triggered",
        severity=source.severity,
        priority_score=priority_score_for_severity(source.severity),
        service_id=source.service_id,
        alert_count=len(alerts_to_move),
        firing_alert_count=firing_moved,
        first_triggered_at=min(a.first_seen_at for a in alerts_to_move),
        last_alert_at=max(a.last_seen_at for a in alerts_to_move),
        metadata_json={"split_from_incident_id": str(source.id)},
    )
    db.add(split_inc)
    await db.flush()

    for alert in alerts_to_move:
        alert.incident_id = split_inc.id

    source.alert_count = max(0, source.alert_count - len(alerts_to_move))
    source.firing_alert_count = max(0, source.firing_alert_count - firing_moved)
    source.updated_at = now

    db.add(
        IncidentTimeline(
            organization_id=organization_id,
            incident_id=source.id,
            actor_user_id=actor.id,
            actor_type="user",
            action="split",
            details={"new_incident_id": str(split_inc.id), "moved_alerts": len(alerts_to_move)},
        )
    )
    db.add(
        IncidentTimeline(
            organization_id=organization_id,
            incident_id=split_inc.id,
            actor_user_id=actor.id,
            actor_type="user",
            action="created",
            details={"split_from_incident_id": str(source.id), "moved_alerts": len(alerts_to_move)},
        )
    )
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor.id,
        actor_ip=actor_ip,
        action="incident.split",
        resource_type="incident",
        resource_id=str(split_inc.id),
        changes={"from_incident_id": str(source.id), "alert_count": len(alerts_to_move)},
    )
    await event_bus.publish_in_tx(
        db,
        "incident.created",
        {
            "organization_id": str(organization_id),
            "id": str(split_inc.id),
            "incident_id": str(split_inc.id),
            "severity": split_inc.severity,
            "status": split_inc.status,
            "service_id": str(split_inc.service_id) if split_inc.service_id else None,
        },
    )
    if split_inc.service_id:
        await event_bus.publish_in_tx(
            db,
            "service.health.updated",
            {
                "organization_id": str(organization_id),
                "service_id": str(split_inc.service_id),
                "incident_id": str(split_inc.id),
                "severity": split_inc.severity,
                "status": split_inc.status,
            },
        )
    await db.commit()
    await db.refresh(split_inc)
    return split_inc
