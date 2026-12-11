"""Organization-scoped recurring issue analytics, severity trends, and rule-based RCA summaries."""

import uuid
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.alert import Alert
from app.models.incident import Incident, IncidentAlert
from app.models.service import Service
from app.schemas.push import (
    AnalyticsSummaryOut,
    RecurringIssueOut,
    RootCauseSummaryOut,
    SeverityTrendPoint,
)
from app.services.deduplication_service import infer_alert_type, severity_rank

_ACTIVE_STATUSES = {"triggered", "acknowledged", "investigating"}

_RCA_LABELS: dict[str, str] = {
    "service_dependency": "Cascading Service Dependency",
    "infrastructure_saturation": "Infrastructure / Resource Saturation",
    "noise_loop": "Sustained Failure Loop",
    "single_signal": "Isolated Single-Signal Anomaly",
}


def _classify_incident_rca(
    alerts: list[Alert],
    links: list[IncidentAlert],
) -> str:
    """Classify an incident into a deterministic rule-based RCA category."""
    if any(lk.correlation_reason.startswith("service_dependency:") for lk in links):
        return "service_dependency"
    alert_types = {infer_alert_type(a.alert_name, a.labels) for a in alerts}
    if len(alert_types & {"cpu", "memory", "disk", "database"}) >= 2:
        return "infrastructure_saturation"
    if any(a.occurrence_count >= 5 for a in alerts):
        return "noise_loop"
    return "single_signal"


def _truncate_bucket(dt: datetime, granularity: str) -> datetime:
    """Match PostgreSQL date_trunc('hour' | 'day', ts AT TIME ZONE 'UTC')."""
    utc_dt = dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    if granularity == "hour":
        return utc_dt.replace(minute=0, second=0, microsecond=0)
    return utc_dt.replace(hour=0, minute=0, second=0, microsecond=0)


async def compute_org_incident_insights(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    window_hours: int,
    cutoff: datetime | None = None,
    incidents: list[Incident] | None = None,
    service_slug_by_id: dict[uuid.UUID, str] | None = None,
) -> tuple[list[RecurringIssueOut], list[SeverityTrendPoint], list[RootCauseSummaryOut]]:
    """Compute org-scoped recurring issues, severity trends, and rule-based RCA summaries.

    Accepts optional preloaded ``incidents`` and ``service_slug_by_id`` from
    ``analytics_service.get_analytics_summary`` so callers avoid duplicate scans of
    ``incidents`` and ``services`` and avoid any N+1 queries.
    """
    effective_cutoff = cutoff or (datetime.now(UTC) - timedelta(hours=window_hours))

    if incidents is None:
        inc_stmt = (
            select(Incident)
            .options(selectinload(Incident.alerts))
            .where(Incident.organization_id == organization_id)
            .where(Incident.first_triggered_at >= effective_cutoff)
            .order_by(Incident.last_alert_at.desc())
        )
        incidents = list((await db.execute(inc_stmt)).scalars().all())

    if not incidents:
        return [], [], []

    inc_ids = [inc.id for inc in incidents]
    link_rows = (
        await db.execute(
            select(IncidentAlert)
            .where(IncidentAlert.organization_id == organization_id)
            .where(IncidentAlert.incident_id.in_(inc_ids))
        )
    ).scalars().all()
    links_by_inc: dict[uuid.UUID, list[IncidentAlert]] = defaultdict(list)
    for lk in link_rows:
        links_by_inc[lk.incident_id].append(lk)

    resolved_slugs = service_slug_by_id
    if resolved_slugs is None:
        service_ids = {inc.service_id for inc in incidents if inc.service_id is not None}
        resolved_slugs = {}
        if service_ids:
            svc_rows = await db.execute(
                select(Service.id, Service.slug)
                .where(Service.organization_id == organization_id)
                .where(Service.id.in_(list(service_ids)))
            )
            resolved_slugs = {sid: slug for sid, slug in svc_rows.all()}

    # 1. Recurring issues grouped by correlation_key strictly within this organization
    grouped: dict[str, list[Incident]] = defaultdict(list)
    granularity = "hour" if window_hours <= 48 else "day"
    sev_buckets: dict[datetime, dict[str, int]] = {}
    cat_counts: Counter[str] = Counter()
    sample_titles: dict[str, str] = {}

    for inc in incidents:
        grouped[inc.correlation_key].append(inc)

        # Compute severity trend bucket directly from loaded window incidents (avoids extra SQL)
        bucket_dt = _truncate_bucket(inc.first_triggered_at, granularity)
        sev_entry = sev_buckets.setdefault(bucket_dt, {"P1": 0, "P2": 0, "P3": 0, "P4": 0})
        if inc.severity in sev_entry:
            sev_entry[inc.severity] += 1

        # Deterministic rule-based root-cause category summary
        cat = _classify_incident_rca(list(inc.alerts), links_by_inc.get(inc.id, []))
        cat_counts[cat] += 1
        sample_titles.setdefault(cat, inc.title)

    recurring: list[RecurringIssueOut] = []
    for corr_key, items in grouped.items():
        latest = max(items, key=lambda x: x.last_alert_at)
        highest = max(items, key=lambda x: severity_rank(x.severity)).severity
        open_cnt = sum(1 for x in items if x.status in _ACTIVE_STATUSES)
        total_hits = sum(
            (sum(a.occurrence_count for a in inc.alerts) or inc.alert_count)
            for inc in items
        )
        svc_slug = (
            resolved_slugs.get(latest.service_id) if latest.service_id is not None else None
        )
        recurring.append(
            RecurringIssueOut(
                correlation_key=corr_key,
                title=latest.title,
                service_slug=svc_slug,
                incident_count=len(items),
                total_alert_hits=total_hits,
                highest_severity=highest,
                last_seen_at=latest.last_alert_at,
                open_count=open_cnt,
            )
        )

    recurring.sort(
        key=lambda r: (r.incident_count, r.total_alert_hits, r.last_seen_at),
        reverse=True,
    )

    label_fmt = "%H:%M" if granularity == "hour" else "%Y-%m-%d"
    severity_trends = [
        SeverityTrendPoint(
            bucket=bucket_dt.strftime(label_fmt),
            p1=counts["P1"],
            p2=counts["P2"],
            p3=counts["P3"],
            p4=counts["P4"],
        )
        for bucket_dt, counts in sorted(sev_buckets.items(), key=lambda kv: kv[0])
    ]

    total_incs = len(incidents)
    root_cause_summaries = [
        RootCauseSummaryOut(
            category=cat,
            label=_RCA_LABELS.get(cat, cat.replace("_", " ").title()),
            incident_count=count,
            percentage=round((count / total_incs) * 100.0, 1) if total_incs else 0.0,
            sample_title=sample_titles.get(cat),
            methodology="rule_based_heuristic",
        )
        for cat, count in cat_counts.most_common()
    ]

    return recurring[:8], severity_trends, root_cause_summaries


async def enrich_analytics_with_org_insights(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    window_hours: int,
    summary: AnalyticsSummaryOut,
    incidents: list[Incident] | None = None,
    service_slug_by_id: dict[uuid.UUID, str] | None = None,
) -> AnalyticsSummaryOut:
    """Compute org-scoped recurring issues, severity trends, and rule-based RCA summaries."""
    if not isinstance(db, AsyncSession):
        return summary
    recurring, severity_trends, root_cause_summaries = await compute_org_incident_insights(
        db,
        organization_id=organization_id,
        window_hours=window_hours,
        incidents=incidents,
        service_slug_by_id=service_slug_by_id,
    )
    if not recurring and not severity_trends and not root_cause_summaries:
        return summary

    return summary.model_copy(
        update={
            "recurring_issues": recurring,
            "severity_trends": severity_trends,
            "root_cause_summaries": root_cause_summaries,
        }
    )
