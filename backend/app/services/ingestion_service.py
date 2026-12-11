"""Transactional alert ingestion, idempotency, retry handling, deduplication & correlation."""

import asyncio
import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import asyncpg
import structlog
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.event_bus import event_bus
from app.core.exceptions import ConflictError, DatabaseUnavailableError
from app.core.metrics import (
    ALERT_OUTCOMES_TOTAL,
    WEBHOOK_DURATION_SECONDS,
    WEBHOOK_REQUESTS_TOTAL,
)
from app.models.alert import Alert, AlertEvent, WebhookDelivery
from app.models.incident import CorrelationRule, Incident, IncidentAlert, IncidentTimeline
from app.models.organization import LEGACY_ORG_ID
from app.models.service import Service, ServiceDependency
from app.schemas.webhook import (
    AlertmanagerWebhookV4,
    IngestAlertOutcome,
    IngestSummaryResponse,
)
from app.services.alert_adapters import (
    NormalizedAlert,
    NormalizedWebhookBatch,
    PrometheusAlertmanagerAdapter,
)
from app.services.correlation_service import (
    CorrelationDecision,
    IncidentCandidate,
    evaluate_correlation,
    select_correlated_incident,
)
from app.services.deduplication_service import (
    compute_canonical_fingerprint,
    compute_dedup_key,
    compute_payload_hash,
    evaluate_dedup_decision,
    infer_alert_type,
    priority_score_for_severity,
    severity_rank,
)
from app.services.escalation_service import compute_initial_next_escalation
from app.services.silence_service import find_matching_silence, get_active_silences

logger = structlog.get_logger(__name__)

_MAX_DB_RETRIES = 3


@dataclass
class _PreparedAlert:
    normalized: NormalizedAlert
    alert_type: str
    fingerprint: str
    dedup_key: str
    payload_hash: str
    decision: CorrelationDecision


async def _acquire_advisory_lock(db: AsyncSession, key: str) -> None:
    """Serialize concurrent transactions acting on the same dedup or correlation key."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
        {"lock_key": key},
    )


def _prepare_batch(
    batch: NormalizedWebhookBatch,
    rules: list[CorrelationRule],
    ignored_labels: list[str],
    default_window_seconds: int,
) -> list[_PreparedAlert]:
    prepared: list[_PreparedAlert] = []
    for item in batch.alerts:
        alert_type = infer_alert_type(item.alert_name, item.labels)
        fingerprint = compute_canonical_fingerprint(
            item.labels,
            ignored_labels,
            item.fingerprint,
        )
        dedup_key = compute_dedup_key(
            item.source,
            item.labels,
            ignored_labels,
            item.fingerprint,
        )
        payload_hash = compute_payload_hash(item.status, item.labels, item.annotations)
        decision = evaluate_correlation(item.labels, rules, default_window_seconds)
        prepared.append(
            _PreparedAlert(
                normalized=item,
                alert_type=alert_type,
                fingerprint=fingerprint,
                dedup_key=dedup_key,
                payload_hash=payload_hash,
                decision=decision,
            )
        )

    prepared.sort(
        key=lambda a: (
            a.dedup_key,
            (
                (a.normalized.ends_at or a.normalized.starts_at)
                if a.normalized.status == "resolved"
                else a.normalized.starts_at
            ),
            0 if a.normalized.status == "firing" else 1,
            a.decision.correlation_key,
        )
    )
    return prepared


def _build_incident_title(prepared: _PreparedAlert) -> str:
    item = prepared.normalized
    summary = item.annotations.get("summary")
    if summary:
        return summary[:250]
    svc = item.labels.get("service") or item.labels.get("job")
    if svc:
        return f"[{svc}] {item.alert_name}"[:250]
    return item.alert_name[:250]


async def _resolve_service_id(
    db: AsyncSession,
    organization_id: uuid.UUID,
    prepared: _PreparedAlert,
    service_cache: dict[str, uuid.UUID | None],
) -> uuid.UUID | None:
    if prepared.decision.target_service_id is not None:
        return prepared.decision.target_service_id
    labels = prepared.normalized.labels
    slug = (labels.get("service") or labels.get("job") or "").strip().lower()
    if not slug:
        return None
    if slug in service_cache:
        return service_cache[slug]
    res = await db.execute(
        select(Service.id).where(
            Service.organization_id == organization_id,
            Service.slug == slug,
        )
    )
    svc_id = res.scalar_one_or_none()
    service_cache[slug] = svc_id
    return svc_id


async def _load_dependency_edges(
    db: AsyncSession,
    organization_id: uuid.UUID,
) -> tuple[set[tuple[str, str]], dict[uuid.UUID, str]]:
    svc_rows = (
        await db.execute(
            select(Service.id, Service.slug).where(Service.organization_id == organization_id)
        )
    ).all()
    id_to_slug = {row[0]: row[1] for row in svc_rows}
    dep_rows = (
        await db.execute(
            select(ServiceDependency.service_id, ServiceDependency.depends_on_service_id).where(
                ServiceDependency.organization_id == organization_id
            )
        )
    ).all()
    edges: set[tuple[str, str]] = set()
    for src_id, dst_id in dep_rows:
        src_slug = id_to_slug.get(src_id)
        dst_slug = id_to_slug.get(dst_id)
        if src_slug and dst_slug:
            edges.add((src_slug, dst_slug))
    return edges, id_to_slug


def _build_dependency_components(dependency_edges: set[tuple[str, str]]) -> dict[str, str]:
    """Map each service in a dependency graph to a canonical connected-component root."""
    adj: dict[str, set[str]] = {}
    for src, dst in dependency_edges:
        adj.setdefault(src, set()).add(dst)
        adj.setdefault(dst, set()).add(src)

    comp_root: dict[str, str] = {}
    for start in adj:
        if start in comp_root:
            continue
        stack = [start]
        visited: set[str] = set()
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            stack.extend(adj.get(cur, set()) - visited)
        root = min(visited)
        for node in visited:
            comp_root[node] = root
    return comp_root


def _collect_batch_lock_keys(
    organization_id: uuid.UUID,
    prepared_items: list[_PreparedAlert],
    dep_components: dict[str, str],
) -> list[str]:
    """Collect deduplicated sorted advisory lock keys across dedup, correlation, & topology."""
    keys: set[str] = set()
    org_prefix = str(organization_id)
    for item in prepared_items:
        labels = item.normalized.labels
        env = (labels.get("env") or labels.get("environment") or "default").strip().lower()
        cluster = (labels.get("cluster") or labels.get("region") or "default").strip().lower()
        svc_slug = (labels.get("service") or labels.get("app") or "").strip().lower()
        infra_host = (labels.get("node") or labels.get("host") or "").strip().lower()

        keys.add(f"{org_prefix}:{item.dedup_key}")
        keys.add(f"{org_prefix}:{item.decision.correlation_key}")
        if svc_slug and svc_slug in dep_components:
            keys.add(f"{org_prefix}:topo:{env}:{cluster}:{dep_components[svc_slug]}")
        if infra_host:
            keys.add(f"{org_prefix}:infra:{env}:{cluster}:{infra_host}")
    return sorted(keys)


def _incident_to_candidate(inc: Incident, id_to_slug: dict[uuid.UUID, str]) -> IncidentCandidate:
    meta = inc.metadata_json or {}
    slug = id_to_slug.get(inc.service_id) if inc.service_id else None
    if not slug and isinstance(meta.get("service"), str):
        slug = meta["service"]
    return IncidentCandidate(
        id=inc.id,
        correlation_key=inc.correlation_key,
        service_slug=slug,
        env=str(meta.get("env") or "default"),
        cluster=str(meta.get("cluster") or "default"),
        infra_host=str(meta.get("infra_host")) if meta.get("infra_host") else None,
        last_alert_at=inc.last_alert_at,
        first_triggered_at=inc.first_triggered_at,
    )


def _is_transient_db_error(exc: BaseException) -> bool:
    orig = getattr(exc, "orig", exc)
    transient_types = (
        asyncpg.SerializationError,
        asyncpg.DeadlockDetectedError,
        asyncpg.UniqueViolationError,
        asyncpg.TooManyConnectionsError,
        asyncpg.ConnectionDoesNotExistError,
    )
    return isinstance(orig, transient_types) or isinstance(exc, OperationalError)


def _compute_batch_hash(batch: NormalizedWebhookBatch) -> str:
    canonical = [
        {
            "source": a.source,
            "status": a.status,
            "alert_name": a.alert_name,
            "severity": a.severity,
            "labels": dict(sorted(a.labels.items())),
            "annotations": dict(sorted(a.annotations.items())),
        }
        for a in batch.alerts
    ]
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def ingest_normalized_batch(
    db: AsyncSession,
    batch: NormalizedWebhookBatch,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    idempotency_key: str | None = None,
) -> tuple[IngestSummaryResponse, list[dict[str, Any]], int]:
    """Ingest a normalized alert batch with retry handling and HTTP idempotency."""
    batch_hash = _compute_batch_hash(batch)

    for attempt in range(1, _MAX_DB_RETRIES + 1):
        try:
            return await _execute_ingestion_tx(
                db,
                batch,
                organization_id=organization_id,
                batch_hash=batch_hash,
                idempotency_key=idempotency_key,
            )
        except ConflictError:
            await db.rollback()
            raise
        except (DBAPIError, SQLAlchemyError, OSError, TimeoutError) as exc:
            await db.rollback()
            if attempt < _MAX_DB_RETRIES and _is_transient_db_error(exc):
                logger.warning(
                    "ingestion_transient_db_retry",
                    attempt=attempt,
                    error=type(exc).__name__,
                )
                await asyncio.sleep(0.03 * attempt)
                continue
            WEBHOOK_REQUESTS_TOTAL.labels(status="db_error").inc()
            logger.error(
                "ingestion_database_failure",
                organization_id=str(organization_id),
                error_type=type(exc).__name__,
            )
            raise DatabaseUnavailableError(
                "Database temporarily unavailable while ingesting alert batch"
            ) from exc

    raise DatabaseUnavailableError("Database ingestion retries exhausted")


async def _execute_ingestion_tx(
    db: AsyncSession,
    batch: NormalizedWebhookBatch,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    batch_hash: str,
    idempotency_key: str | None,
) -> tuple[IngestSummaryResponse, list[dict[str, Any]], int]:
    settings = get_settings()
    now = datetime.now(UTC)

    if idempotency_key:
        await _acquire_advisory_lock(db, f"idem:{organization_id}:{idempotency_key}")
        existing_res = await db.execute(
            select(WebhookDelivery).where(
                WebhookDelivery.organization_id == organization_id,
                WebhookDelivery.idempotency_key == idempotency_key,
            )
        )
        delivery = existing_res.scalar_one_or_none()
        if delivery is not None:
            if delivery.payload_hash != batch_hash:
                raise ConflictError(
                    "Idempotency-Key already used with a different alert payload"
                )
            replayed = IngestSummaryResponse.model_validate(delivery.response_body)
            replayed.idempotent_replay = True
            WEBHOOK_REQUESTS_TOTAL.labels(status="idempotent_replay").inc()
            return replayed, [], 200

    with WEBHOOK_DURATION_SECONDS.time():
        rules = list(
            (
                await db.execute(
                    select(CorrelationRule).where(
                        CorrelationRule.organization_id == organization_id,
                        CorrelationRule.is_enabled.is_(True),
                    )
                )
            )
            .scalars()
            .all()
        )
        silences = await get_active_silences(db, now, organization_id=organization_id)
        dependency_edges, id_to_slug = await _load_dependency_edges(db, organization_id)

        prepared_items = _prepare_batch(
            batch,
            rules,
            settings.DEDUP_IGNORED_LABELS,
            settings.CORRELATION_DEFAULT_WINDOW_SECONDS,
        )
        dep_components = _build_dependency_components(dependency_edges)
        for lock_key in _collect_batch_lock_keys(organization_id, prepared_items, dep_components):
            await _acquire_advisory_lock(db, lock_key)

        open_incidents_rows = list(
            (
                await db.execute(
                    select(Incident).where(
                        Incident.organization_id == organization_id,
                        Incident.status.in_(["triggered", "acknowledged", "investigating"]),
                    )
                )
            )
            .scalars()
            .all()
        )
        open_candidates: list[IncidentCandidate] = [
            _incident_to_candidate(inc, id_to_slug) for inc in open_incidents_rows
        ]

        service_cache: dict[str, uuid.UUID | None] = {}
        outcomes: list[IngestAlertOutcome] = []
        push_candidates: list[dict[str, Any]] = []
        counts = {
            "created": 0,
            "attached": 0,
            "deduplicated": 0,
            "resolved": 0,
            "suppressed": 0,
            "noop": 0,
        }

        for item in prepared_items:
            norm = item.normalized
            event_time = (
                (norm.ends_at or norm.starts_at or now)
                if norm.status == "resolved"
                else (norm.starts_at or now)
            )

            matched_silence = find_matching_silence(norm.labels, silences)
            if norm.status == "firing" and matched_silence is not None:
                suppressed_alert = Alert(
                    organization_id=organization_id,
                    incident_id=None,
                    fingerprint=item.fingerprint,
                    dedup_key=item.dedup_key,
                    alert_name=norm.alert_name,
                    status="suppressed",
                    severity=norm.severity,
                    source=norm.source,
                    labels=norm.labels,
                    annotations=norm.annotations,
                    generator_url=norm.generator_url,
                    starts_at=norm.starts_at,
                    ends_at=norm.ends_at,
                    occurrence_count=1,
                    first_seen_at=event_time,
                    last_seen_at=event_time,
                    last_payload_hash=item.payload_hash,
                    raw_payload=norm.raw_payload,
                )
                db.add(suppressed_alert)
                await db.flush()
                db.add(
                    AlertEvent(
                        organization_id=organization_id,
                        alert_id=suppressed_alert.id,
                        incident_id=None,
                        event_type="suppressed",
                        payload={
                            "silence_id": str(matched_silence.id),
                            "silence_name": matched_silence.name,
                        },
                    )
                )
                counts["suppressed"] += 1
                ALERT_OUTCOMES_TOTAL.labels(outcome="suppressed").inc()
                outcomes.append(
                    IngestAlertOutcome(
                        alert_id=suppressed_alert.id,
                        incident_id=None,
                        dedup_key=item.dedup_key,
                        correlation_key=item.decision.correlation_key,
                        source=norm.source,
                        outcome="suppressed",
                    )
                )
                continue

            active_alert = (
                await db.execute(
                    select(Alert)
                    .where(
                        Alert.organization_id == organization_id,
                        Alert.dedup_key == item.dedup_key,
                        Alert.status == "firing",
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()

            recent_resolved_at = (
                await db.execute(
                    select(Alert.last_seen_at)
                    .where(
                        Alert.organization_id == organization_id,
                        Alert.dedup_key == item.dedup_key,
                        Alert.status == "resolved",
                    )
                    .order_by(Alert.last_seen_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

            dedup_decision = evaluate_dedup_decision(
                has_active_firing=active_alert is not None,
                active_last_seen_at=active_alert.last_seen_at if active_alert else None,
                active_first_seen_at=active_alert.first_seen_at if active_alert else None,
                incoming_status=norm.status,
                incoming_time=event_time,
                dedup_window_seconds=settings.DEDUP_WINDOW_SECONDS,
                recent_resolved_at=recent_resolved_at,
                flap_window_seconds=settings.DEDUP_FLAP_WINDOW_SECONDS,
            )

            if dedup_decision.action == "noop":
                db.add(
                    AlertEvent(
                        organization_id=organization_id,
                        alert_id=None,
                        incident_id=None,
                        event_type="noop_resolved",
                        payload={
                            "dedup_key": item.dedup_key,
                            "alert_name": norm.alert_name,
                            "source": norm.source,
                        },
                    )
                )
                counts["noop"] += 1
                ALERT_OUTCOMES_TOTAL.labels(outcome="noop").inc()
                outcomes.append(
                    IngestAlertOutcome(
                        dedup_key=item.dedup_key,
                        correlation_key=item.decision.correlation_key,
                        source=norm.source,
                        outcome="noop",
                    )
                )
                continue

            if dedup_decision.action == "resolve" and active_alert is not None:
                active_alert.status = "resolved"
                active_alert.ends_at = norm.ends_at or event_time
                if event_time > active_alert.last_seen_at:
                    active_alert.last_seen_at = event_time
                active_alert.last_payload_hash = item.payload_hash
                db.add(
                    AlertEvent(
                        organization_id=organization_id,
                        alert_id=active_alert.id,
                        incident_id=active_alert.incident_id,
                        event_type="resolved",
                        payload={"ends_at": active_alert.ends_at.isoformat()},
                    )
                )

                if active_alert.incident_id is not None:
                    incident = (
                        await db.execute(
                            select(Incident)
                            .where(
                                Incident.id == active_alert.incident_id,
                                Incident.organization_id == organization_id,
                            )
                            .with_for_update()
                        )
                    ).scalar_one_or_none()
                    if incident is not None:
                        incident.firing_alert_count = max(0, incident.firing_alert_count - 1)
                        if event_time > incident.last_alert_at:
                            incident.last_alert_at = event_time
                        if (
                            incident.firing_alert_count == 0
                            and incident.auto_resolve_enabled
                            and incident.status in {"triggered", "acknowledged", "investigating"}
                        ):
                            incident.auto_resolve_at = now + timedelta(
                                seconds=settings.AUTO_RESOLVE_GRACE_SECONDS
                            )
                            db.add(
                                IncidentTimeline(
                                    organization_id=organization_id,
                                    incident_id=incident.id,
                                    actor_type="prometheus",
                                    action="all_alerts_cleared",
                                    details={
                                        "auto_resolve_at": incident.auto_resolve_at.isoformat(),
                                        "alert_id": str(active_alert.id),
                                    },
                                )
                            )
                        await event_bus.publish_in_tx(
                            db,
                            "alert.resolved",
                            {
                                "organization_id": str(organization_id),
                                "incident_id": str(incident.id),
                                "alert_id": str(active_alert.id),
                                "severity": incident.severity,
                                "service_id": (
                                    str(incident.service_id) if incident.service_id else None
                                ),
                                "firing_alert_count": incident.firing_alert_count,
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
                                    "firing_alert_count": incident.firing_alert_count,
                                },
                            )
                else:
                    await event_bus.publish_in_tx(
                        db,
                        "alert.resolved",
                        {
                            "organization_id": str(organization_id),
                            "incident_id": None,
                            "alert_id": str(active_alert.id),
                            "severity": None,
                            "service_id": None,
                            "firing_alert_count": 0,
                        },
                    )

                counts["resolved"] += 1
                ALERT_OUTCOMES_TOTAL.labels(outcome="resolved").inc()
                outcomes.append(
                    IngestAlertOutcome(
                        alert_id=active_alert.id,
                        incident_id=active_alert.incident_id,
                        dedup_key=item.dedup_key,
                        correlation_key=item.decision.correlation_key,
                        source=norm.source,
                        outcome="resolved",
                    )
                )
                continue

            if dedup_decision.action == "duplicate" and active_alert is not None:
                active_alert.occurrence_count += 1
                if event_time < active_alert.first_seen_at:
                    active_alert.first_seen_at = event_time
                if norm.starts_at < active_alert.starts_at:
                    active_alert.starts_at = norm.starts_at
                if event_time > active_alert.last_seen_at:
                    active_alert.last_seen_at = event_time
                payload_changed = active_alert.last_payload_hash != item.payload_hash
                if payload_changed:
                    active_alert.annotations = norm.annotations
                    active_alert.last_payload_hash = item.payload_hash
                    active_alert.raw_payload = norm.raw_payload

                db.add(
                    AlertEvent(
                        organization_id=organization_id,
                        alert_id=active_alert.id,
                        incident_id=active_alert.incident_id,
                        event_type="deduplicated",
                        payload={
                            "occurrence_count": active_alert.occurrence_count,
                            "reason": dedup_decision.reason,
                            "raw_alert": norm.raw_payload,
                        },
                    )
                )
                if active_alert.incident_id is not None:
                    incident = (
                        await db.execute(
                            select(Incident)
                            .where(
                                Incident.id == active_alert.incident_id,
                                Incident.organization_id == organization_id,
                            )
                            .with_for_update()
                        )
                    ).scalar_one_or_none()
                    if incident is not None:
                        if event_time < incident.first_triggered_at:
                            incident.first_triggered_at = event_time
                        if event_time > incident.last_alert_at:
                            incident.last_alert_at = event_time
                        incident.auto_resolve_at = None
                        open_candidates = [
                            (
                                _incident_to_candidate(incident, id_to_slug)
                                if c.id == incident.id
                                else c
                            )
                            for c in open_candidates
                        ]
                        await event_bus.publish_in_tx(
                            db,
                            "alert.deduplicated",
                            {
                                "organization_id": str(organization_id),
                                "incident_id": str(incident.id),
                                "alert_id": str(active_alert.id),
                                "occurrence_count": active_alert.occurrence_count,
                                "severity": incident.severity,
                                "service_id": (
                                    str(incident.service_id) if incident.service_id else None
                                ),
                            },
                        )
                        if payload_changed:
                            await event_bus.publish_in_tx(
                                db,
                                "alert.updated",
                                {
                                    "organization_id": str(organization_id),
                                    "id": str(active_alert.id),
                                    "alert_id": str(active_alert.id),
                                    "incident_id": str(incident.id),
                                    "alert_name": active_alert.alert_name,
                                    "status": active_alert.status,
                                    "occurrence_count": active_alert.occurrence_count,
                                    "severity": incident.severity,
                                    "service_id": (
                                        str(incident.service_id) if incident.service_id else None
                                    ),
                                },
                            )

                counts["deduplicated"] += 1
                ALERT_OUTCOMES_TOTAL.labels(outcome="deduplicated").inc()
                outcomes.append(
                    IngestAlertOutcome(
                        alert_id=active_alert.id,
                        incident_id=active_alert.incident_id,
                        dedup_key=item.dedup_key,
                        correlation_key=item.decision.correlation_key,
                        source=norm.source,
                        outcome="deduplicated",
                    )
                )
                continue

            if dedup_decision.action == "historical":
                hist_corr = select_correlated_incident(
                    labels=norm.labels,
                    alert_type=item.alert_type,
                    incoming_time=event_time,
                    open_incidents=open_candidates,
                    dependency_edges=dependency_edges,
                    rules=rules,
                    default_window_seconds=settings.CORRELATION_DEFAULT_WINDOW_SECONDS,
                )
                hist_incident: Incident | None = None
                if hist_corr.incident_id is not None:
                    hist_incident = (
                        await db.execute(
                            select(Incident)
                            .where(
                                Incident.id == hist_corr.incident_id,
                                Incident.organization_id == organization_id,
                            )
                            .with_for_update()
                        )
                    ).scalar_one_or_none()
                hist_alert = Alert(
                    organization_id=organization_id,
                    incident_id=hist_incident.id if hist_incident else None,
                    fingerprint=item.fingerprint,
                    dedup_key=item.dedup_key,
                    alert_name=norm.alert_name,
                    status="expired",
                    severity=norm.severity,
                    source=norm.source,
                    labels=norm.labels,
                    annotations=norm.annotations,
                    generator_url=norm.generator_url,
                    starts_at=norm.starts_at,
                    ends_at=event_time,
                    occurrence_count=1,
                    is_flapping=False,
                    first_seen_at=event_time,
                    last_seen_at=event_time,
                    last_payload_hash=item.payload_hash,
                    raw_payload=norm.raw_payload,
                )
                db.add(hist_alert)
                await db.flush()
                if hist_incident is not None:
                    hist_incident.alert_count += 1
                    if event_time < hist_incident.first_triggered_at:
                        hist_incident.first_triggered_at = event_time
                    db.add(
                        IncidentAlert(
                            organization_id=organization_id,
                            incident_id=hist_incident.id,
                            alert_id=hist_alert.id,
                            correlation_reason=hist_corr.reason,
                            correlation_score=hist_corr.score,
                        )
                    )
                db.add(
                    AlertEvent(
                        organization_id=organization_id,
                        alert_id=hist_alert.id,
                        incident_id=hist_incident.id if hist_incident else None,
                        event_type="received",
                        payload={
                            "historical": True,
                            "reason": dedup_decision.reason,
                            "alert_name": norm.alert_name,
                        },
                    )
                )
                outcome_key: Literal["attached", "noop"] = (
                    "attached" if hist_incident is not None else "noop"
                )
                counts[outcome_key] += 1
                ALERT_OUTCOMES_TOTAL.labels(outcome=outcome_key).inc()
                outcomes.append(
                    IngestAlertOutcome(
                        alert_id=hist_alert.id,
                        incident_id=hist_incident.id if hist_incident else None,
                        dedup_key=item.dedup_key,
                        correlation_key=hist_corr.decision.correlation_key,
                        source=norm.source,
                        outcome=outcome_key,
                    )
                )
                continue

            # New firing alert (or expired dedup window -> preserve old alert as 'expired')
            if dedup_decision.action == "expired_new" and active_alert is not None:
                active_alert.status = "expired"
                active_alert.ends_at = active_alert.last_seen_at
                await db.flush()

            corr_match = select_correlated_incident(
                labels=norm.labels,
                alert_type=item.alert_type,
                incoming_time=event_time,
                open_incidents=open_candidates,
                dependency_edges=dependency_edges,
                rules=rules,
                default_window_seconds=settings.CORRELATION_DEFAULT_WINDOW_SECONDS,
            )

            target_incident: Incident | None = None
            if corr_match.incident_id is not None:
                target_incident = (
                    await db.execute(
                        select(Incident)
                        .where(
                            Incident.id == corr_match.incident_id,
                            Incident.organization_id == organization_id,
                        )
                        .with_for_update()
                    )
                ).scalar_one_or_none()

            service_id = await _resolve_service_id(db, organization_id, item, service_cache)
            svc_slug = (
                (norm.labels.get("service") or norm.labels.get("app") or "").strip().lower()
                or None
            )
            infra_host = (
                (norm.labels.get("node") or norm.labels.get("host") or "").strip().lower()
                or None
            )

            new_alert = Alert(
                organization_id=organization_id,
                incident_id=None,
                fingerprint=item.fingerprint,
                dedup_key=item.dedup_key,
                alert_name=norm.alert_name,
                status="firing",
                severity=norm.severity,
                source=norm.source,
                labels=norm.labels,
                annotations=norm.annotations,
                generator_url=norm.generator_url,
                starts_at=norm.starts_at,
                ends_at=None,
                occurrence_count=1,
                is_flapping=dedup_decision.is_flapping,
                first_seen_at=event_time,
                last_seen_at=event_time,
                last_payload_hash=item.payload_hash,
                raw_payload=norm.raw_payload,
            )

            if target_incident is None:
                initial_escalation_at = await compute_initial_next_escalation(
                    db,
                    organization_id=organization_id,
                    service_id=service_id,
                    base_time=now,
                )
                target_incident = Incident(
                    organization_id=organization_id,
                    title=_build_incident_title(item),
                    summary=norm.annotations.get("description") or norm.annotations.get("summary"),
                    correlation_key=corr_match.decision.correlation_key,
                    status="triggered",
                    severity=corr_match.decision.computed_severity,
                    priority_score=priority_score_for_severity(corr_match.decision.computed_severity),
                    service_id=service_id,
                    alert_count=1,
                    firing_alert_count=1,
                    first_triggered_at=event_time,
                    last_alert_at=event_time,
                    auto_resolve_enabled=True,
                    escalation_step=0,
                    next_escalation_at=initial_escalation_at,
                    metadata_json={
                        "matched_rule_id": (
                            str(corr_match.decision.matched_rule_id)
                            if corr_match.decision.matched_rule_id
                            else None
                        ),
                        "matched_rule_name": corr_match.decision.matched_rule_name,
                        "source": norm.source,
                        "service": svc_slug,
                        "env": (
                            norm.labels.get("env") or norm.labels.get("environment") or "default"
                        )
                        .strip()
                        .lower(),
                        "cluster": (
                            norm.labels.get("cluster") or norm.labels.get("region") or "default"
                        )
                        .strip()
                        .lower(),
                        "infra_host": infra_host,
                    },
                )
                db.add(target_incident)
                await db.flush()
                if service_id and svc_slug:
                    id_to_slug[service_id] = svc_slug
                open_candidates.append(_incident_to_candidate(target_incident, id_to_slug))

                new_alert.incident_id = target_incident.id
                db.add(new_alert)
                await db.flush()

                db.add(
                    IncidentAlert(
                        organization_id=organization_id,
                        incident_id=target_incident.id,
                        alert_id=new_alert.id,
                        correlation_reason=corr_match.reason,
                        correlation_score=corr_match.score,
                    )
                )
                db.add(
                    AlertEvent(
                        organization_id=organization_id,
                        alert_id=new_alert.id,
                        incident_id=target_incident.id,
                        event_type="reopened" if dedup_decision.is_flapping else "received",
                        payload={"alert_name": norm.alert_name, "source": norm.source},
                    )
                )
                db.add(
                    IncidentTimeline(
                        organization_id=organization_id,
                        incident_id=target_incident.id,
                        actor_type="prometheus" if norm.source == "prometheus" else "system",
                        action="created",
                        details={
                            "alert_id": str(new_alert.id),
                            "alert_name": norm.alert_name,
                            "correlation_key": corr_match.decision.correlation_key,
                            "correlation_reason": corr_match.reason,
                            "severity": target_incident.severity,
                        },
                    )
                )

                await event_bus.publish_in_tx(
                    db,
                    "incident.created",
                    {
                        "organization_id": str(organization_id),
                        "id": str(target_incident.id),
                        "incident_id": str(target_incident.id),
                        "incident_number": target_incident.incident_number,
                        "title": target_incident.title,
                        "severity": target_incident.severity,
                        "status": target_incident.status,
                        "service_id": (
                            str(target_incident.service_id)
                            if target_incident.service_id
                            else None
                        ),
                    },
                )
                await event_bus.publish_in_tx(
                    db,
                    "alert.created",
                    {
                        "organization_id": str(organization_id),
                        "id": str(new_alert.id),
                        "alert_id": str(new_alert.id),
                        "incident_id": str(target_incident.id),
                        "alert_name": norm.alert_name,
                        "status": new_alert.status,
                        "severity": target_incident.severity,
                        "source": norm.source,
                        "service_id": (
                            str(target_incident.service_id)
                            if target_incident.service_id
                            else None
                        ),
                    },
                )
                if target_incident.service_id is not None:
                    await event_bus.publish_in_tx(
                        db,
                        "service.health.updated",
                        {
                            "organization_id": str(organization_id),
                            "service_id": str(target_incident.service_id),
                            "incident_id": str(target_incident.id),
                            "severity": target_incident.severity,
                            "status": target_incident.status,
                            "firing_alert_count": target_incident.firing_alert_count,
                        },
                    )
                push_candidates.append(
                    {
                        "organization_id": str(organization_id),
                        "incident_id": str(target_incident.id),
                        "incident_number": target_incident.incident_number,
                        "title": target_incident.title,
                        "severity": target_incident.severity,
                        "event": "created",
                    }
                )

                counts["created"] += 1
                ALERT_OUTCOMES_TOTAL.labels(outcome="created").inc()
                outcomes.append(
                    IngestAlertOutcome(
                        alert_id=new_alert.id,
                        incident_id=target_incident.id,
                        dedup_key=item.dedup_key,
                        correlation_key=corr_match.decision.correlation_key,
                        source=norm.source,
                        outcome="created",
                    )
                )
            else:
                new_alert.incident_id = target_incident.id
                db.add(new_alert)
                await db.flush()

                target_incident.alert_count += 1
                target_incident.firing_alert_count += 1
                if event_time < target_incident.first_triggered_at:
                    target_incident.first_triggered_at = event_time
                if event_time > target_incident.last_alert_at:
                    target_incident.last_alert_at = event_time
                target_incident.auto_resolve_at = None
                if target_incident.service_id is None and service_id is not None:
                    target_incident.service_id = service_id

                # Refresh open_candidates timestamp for subsequent alerts in the same batch
                open_candidates = [
                    (
                        _incident_to_candidate(target_incident, id_to_slug)
                        if c.id == target_incident.id
                        else c
                    )
                    for c in open_candidates
                ]

                db.add(
                    IncidentAlert(
                        organization_id=organization_id,
                        incident_id=target_incident.id,
                        alert_id=new_alert.id,
                        correlation_reason=corr_match.reason,
                        correlation_score=corr_match.score,
                    )
                )

                escalated = False
                if severity_rank(corr_match.decision.computed_severity) > severity_rank(
                    target_incident.severity
                ):
                    old_sev = target_incident.severity
                    target_incident.severity = corr_match.decision.computed_severity
                    target_incident.priority_score = priority_score_for_severity(
                        target_incident.severity
                    )
                    escalated = True
                    db.add(
                        IncidentTimeline(
                            organization_id=organization_id,
                            incident_id=target_incident.id,
                            actor_type="prometheus" if norm.source == "prometheus" else "system",
                            action="escalated",
                            details={
                                "from": old_sev,
                                "to": target_incident.severity,
                                "trigger_alert_id": str(new_alert.id),
                            },
                        )
                    )

                db.add(
                    AlertEvent(
                        organization_id=organization_id,
                        alert_id=new_alert.id,
                        incident_id=target_incident.id,
                        event_type="reopened" if dedup_decision.is_flapping else "received",
                        payload={
                            "alert_name": norm.alert_name,
                            "correlated": True,
                            "reason": corr_match.reason,
                        },
                    )
                )
                db.add(
                    IncidentTimeline(
                        organization_id=organization_id,
                        incident_id=target_incident.id,
                        actor_type="prometheus" if norm.source == "prometheus" else "system",
                        action="alert_attached",
                        details={
                            "alert_id": str(new_alert.id),
                            "alert_name": norm.alert_name,
                            "correlation_reason": corr_match.reason,
                            "severity": norm.severity,
                        },
                    )
                )

                await event_bus.publish_in_tx(
                    db,
                    "incident.escalated" if escalated else "alert.attached",
                    {
                        "organization_id": str(organization_id),
                        "incident_id": str(target_incident.id),
                        "alert_id": str(new_alert.id),
                        "alert_name": norm.alert_name,
                        "severity": target_incident.severity,
                        "alert_count": target_incident.alert_count,
                        "firing_alert_count": target_incident.firing_alert_count,
                        "service_id": (
                            str(target_incident.service_id)
                            if target_incident.service_id
                            else None
                        ),
                    },
                )
                await event_bus.publish_in_tx(
                    db,
                    "alert.created",
                    {
                        "organization_id": str(organization_id),
                        "id": str(new_alert.id),
                        "alert_id": str(new_alert.id),
                        "incident_id": str(target_incident.id),
                        "alert_name": norm.alert_name,
                        "status": new_alert.status,
                        "severity": target_incident.severity,
                        "source": norm.source,
                        "service_id": (
                            str(target_incident.service_id)
                            if target_incident.service_id
                            else None
                        ),
                    },
                )
                if target_incident.service_id is not None:
                    await event_bus.publish_in_tx(
                        db,
                        "service.health.updated",
                        {
                            "organization_id": str(organization_id),
                            "service_id": str(target_incident.service_id),
                            "incident_id": str(target_incident.id),
                            "severity": target_incident.severity,
                            "status": target_incident.status,
                            "firing_alert_count": target_incident.firing_alert_count,
                        },
                    )
                if escalated:
                    push_candidates.append(
                        {
                            "organization_id": str(organization_id),
                            "incident_id": str(target_incident.id),
                            "incident_number": target_incident.incident_number,
                            "title": target_incident.title,
                            "severity": target_incident.severity,
                            "event": "escalated",
                        }
                    )

                counts["attached"] += 1
                ALERT_OUTCOMES_TOTAL.labels(outcome="attached").inc()
                outcomes.append(
                    IngestAlertOutcome(
                        alert_id=new_alert.id,
                        incident_id=target_incident.id,
                        dedup_key=item.dedup_key,
                        correlation_key=corr_match.decision.correlation_key,
                        source=norm.source,
                        outcome="attached",
                    )
                )

        http_status = 201 if (counts["created"] > 0 or counts["attached"] > 0) else 200
        persisted_count = (
            counts["created"]
            + counts["attached"]
            + counts["deduplicated"]
            + counts["resolved"]
            + counts["suppressed"]
        )
        summary = IngestSummaryResponse(
            success=True,
            received=len(prepared_items),
            accepted_count=len(prepared_items),
            persisted_count=persisted_count,
            received_at=now,
            source=batch.source,
            idempotent_replay=False,
            created_incidents=counts["created"],
            attached_alerts=counts["attached"],
            deduplicated_alerts=counts["deduplicated"],
            resolved_alerts=counts["resolved"],
            suppressed_alerts=counts["suppressed"],
            noop_alerts=counts["noop"],
            outcomes=outcomes,
        )

        if idempotency_key:
            db.add(
                WebhookDelivery(
                    organization_id=organization_id,
                    idempotency_key=idempotency_key,
                    source=batch.source,
                    payload_hash=batch_hash,
                    status_code=http_status,
                    response_body=summary.model_dump(mode="json"),
                )
            )

        await db.commit()

    WEBHOOK_REQUESTS_TOTAL.labels(status="accepted").inc()
    logger.info(
        "webhook_alerts_ingested",
        organization_id=str(organization_id),
        source=batch.source,
        received=len(prepared_items),
        created_incidents=counts["created"],
        attached=counts["attached"],
        deduplicated=counts["deduplicated"],
        resolved=counts["resolved"],
        suppressed=counts["suppressed"],
        http_status=http_status,
    )

    return summary, push_candidates, http_status


async def ingest_alertmanager_webhook(
    db: AsyncSession,
    webhook: AlertmanagerWebhookV4,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    idempotency_key: str | None = None,
) -> tuple[IngestSummaryResponse, list[dict[str, Any]]]:
    """Compatibility wrapper adapting Prometheus Alertmanager v4 batches."""
    batch = PrometheusAlertmanagerAdapter.adapt(webhook)
    summary, push_candidates, _status = await ingest_normalized_batch(
        db,
        batch,
        organization_id=organization_id,
        idempotency_key=idempotency_key,
    )
    return summary, push_candidates
