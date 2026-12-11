"""Operational metrics, service health, trends, and MTTA/MTTR analytics aggregation."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.alert import Alert, AlertEvent
from app.models.incident import Incident, IncidentTimeline
from app.models.service import Service
from app.schemas.push import (
    AlertTrendPoint,
    AnalyticsBucket,
    AnalyticsSummaryOut,
    IncidentTrendPoint,
    RecentActivityOut,
    ServiceHealthOut,
)

_OPEN_STATUSES = ("triggered", "acknowledged", "investigating")


async def get_analytics_summary(db: AsyncSession, window_hours: int = 24) -> AnalyticsSummaryOut:
    """Compute incident, deduplication, service health, trend, and activity metrics."""
    since = datetime.now(UTC) - timedelta(hours=window_hours)

    total_inc = int(
        (
            await db.execute(
                select(func.count(Incident.id)).where(Incident.created_at >= since)
            )
        ).scalar_one()
    )
    open_sev_rows = (
        await db.execute(
            select(Incident.severity, func.count(Incident.id))
            .where(Incident.status.in_(_OPEN_STATUSES))
            .group_by(Incident.severity)
        )
    ).all()
    open_by_sev = {row[0]: int(row[1]) for row in open_sev_rows}
    open_inc = sum(open_by_sev.values())
    critical_inc = open_by_sev.get("P1", 0)
    high_inc = open_by_sev.get("P2", 0)
    warning_inc = open_by_sev.get("P3", 0)
    info_inc = open_by_sev.get("P4", 0)
    resolved_inc = int(
        (
            await db.execute(
                select(func.count(Incident.id))
                .where(Incident.created_at >= since)
                .where(Incident.status == "resolved")
            )
        ).scalar_one()
    )

    mtta_val = (
        await db.execute(
            select(
                func.avg(
                    func.extract("epoch", Incident.acknowledged_at - Incident.first_triggered_at)
                )
            )
            .where(Incident.created_at >= since)
            .where(Incident.acknowledged_at.is_not(None))
        )
    ).scalar_one()

    mttr_val = (
        await db.execute(
            select(
                func.extract("epoch", Incident.resolved_at - Incident.first_triggered_at)
            )
            .where(Incident.created_at >= since)
            .where(Incident.resolved_at.is_not(None))
        )
    ).scalars().all()
    mttr_avg = round(sum(float(x) for x in mttr_val) / len(mttr_val), 2) if mttr_val else None

    # Alert totals & unique/duplicate rollup in window
    active_alerts = int(
        (
            await db.execute(select(func.count(Alert.id)).where(Alert.status == "firing"))
        ).scalar_one()
    )
    unique_alerts = int(
        (
            await db.execute(
                select(func.count(Alert.id)).where(Alert.last_seen_at >= since)
            )
        ).scalar_one()
    )
    total_hits_val = (
        await db.execute(
            select(func.coalesce(func.sum(Alert.occurrence_count), 0)).where(
                Alert.last_seen_at >= since
            )
        )
    ).scalar_one()
    total_alerts = int(total_hits_val or 0)
    duplicate_alerts = max(0, total_alerts - unique_alerts)

    event_counts_res = await db.execute(
        select(AlertEvent.event_type, func.count(AlertEvent.id))
        .where(AlertEvent.received_at >= since)
        .group_by(AlertEvent.event_type)
    )
    event_map = {row[0]: int(row[1]) for row in event_counts_res.all()}
    total_events = sum(event_map.values())
    dedup_events = event_map.get("deduplicated", 0)
    suppressed_events = event_map.get("suppressed", 0)
    noise_ratio = (
        round(((dedup_events + suppressed_events) / total_events) * 100.0, 2)
        if total_events > 0
        else 0.0
    )

    sev_rows = (
        await db.execute(
            select(Incident.severity, func.count(Incident.id))
            .where(Incident.created_at >= since)
            .group_by(Incident.severity)
        )
    ).all()
    incidents_by_severity = [AnalyticsBucket(key=r[0], count=int(r[1])) for r in sev_rows]

    noisy_rows = (
        await db.execute(
            select(Alert.alert_name, func.sum(Alert.occurrence_count).label("hits"))
            .where(Alert.last_seen_at >= since)
            .group_by(Alert.alert_name)
            .order_by(func.sum(Alert.occurrence_count).desc())
            .limit(8)
        )
    ).all()
    top_noisy_alerts = [AnalyticsBucket(key=r[0], count=int(r[1])) for r in noisy_rows]

    # Service health rollup
    services = list(
        (await db.execute(select(Service).order_by(Service.name.asc()))).scalars().all()
    )
    slug_to_id = {svc.slug: svc.id for svc in services}
    open_inc_rows = (
        await db.execute(
            select(
                Incident.service_id,
                Incident.severity,
                Incident.firing_alert_count,
                Incident.metadata_json,
            ).where(Incident.status.in_(_OPEN_STATUSES))
        )
    ).all()
    svc_stats: dict[object, dict[str, int]] = {}
    svc_envs: dict[object, set[str]] = {}
    for svc_id, sev, firing_cnt, meta_json in open_inc_rows:
        target_svc_id = svc_id
        meta = meta_json if isinstance(meta_json, dict) else {}
        if target_svc_id is None and isinstance(meta.get("service"), str):
            target_svc_id = slug_to_id.get(meta["service"].strip().lower())
        if target_svc_id is None:
            continue
        bucket = svc_stats.setdefault(
            target_svc_id,
            {"open": 0, "P1": 0, "P2": 0, "P3": 0, "P4": 0, "firing": 0},
        )
        bucket["open"] += 1
        bucket["firing"] += int(firing_cnt or 0)
        if sev in {"P1", "P2", "P3", "P4"}:
            bucket[sev] += 1
        env_val = str(meta.get("env") or "").strip().lower()
        if env_val and env_val != "default":
            svc_envs.setdefault(target_svc_id, set()).add(env_val)

    # Supplement observed service environments from recent alerts (never fabricated)
    recent_alert_labels = (
        await db.execute(select(Alert.labels).where(Alert.last_seen_at >= since))
    ).scalars().all()
    for lbl in recent_alert_labels:
        if not isinstance(lbl, dict):
            continue
        svc_slug = str(lbl.get("service") or lbl.get("app") or "").strip().lower()
        target_id = slug_to_id.get(svc_slug)
        if target_id is None:
            continue
        env_val = str(lbl.get("env") or lbl.get("environment") or "").strip().lower()
        if env_val and env_val != "default":
            svc_envs.setdefault(target_id, set()).add(env_val)

    service_health: list[ServiceHealthOut] = []
    for svc in services:
        st = svc_stats.get(
            svc.id, {"open": 0, "P1": 0, "P2": 0, "P3": 0, "P4": 0, "firing": 0}
        )
        highest = next((sev for sev in ("P1", "P2", "P3", "P4") if st[sev] > 0), None)
        if st["P1"] > 0:
            health: str = "critical"
        elif st["open"] > 0:
            health = "degraded"
        else:
            health = "healthy"
        service_health.append(
            ServiceHealthOut(
                service_id=svc.id,
                slug=svc.slug,
                name=svc.name,
                default_severity=svc.default_severity,
                open_incidents=st["open"],
                critical_incidents=st["P1"],
                high_incidents=st["P2"],
                warning_incidents=st["P3"],
                info_incidents=st["P4"],
                highest_severity=highest,
                environments=sorted(svc_envs.get(svc.id, set())),
                firing_alerts=st["firing"],
                health_status=health,  # type: ignore[arg-type]
            )
        )

    # Hourly/daily alert & incident trend buckets
    granularity = "hour" if window_hours <= 48 else "day"
    fmt = "%m-%d %H:00" if granularity == "hour" else "%Y-%m-%d"
    bucket_col = func.date_trunc(granularity, AlertEvent.received_at)
    trend_rows = (
        await db.execute(
            select(
                bucket_col.label("bucket"),
                AlertEvent.event_type,
                func.count(AlertEvent.id),
            )
            .where(AlertEvent.received_at >= since)
            .group_by(bucket_col, AlertEvent.event_type)
            .order_by(bucket_col.asc())
        )
    ).all()
    trend_map: dict[datetime, dict[str, int]] = {}
    for dt_val, ev_type, cnt in trend_rows:
        entry = trend_map.setdefault(dt_val, {"total": 0, "unique": 0, "dup": 0})
        entry["total"] += int(cnt)
        if ev_type in {"received", "reopened"}:
            entry["unique"] += int(cnt)
        elif ev_type == "deduplicated":
            entry["dup"] += int(cnt)

    alert_trends = [
        AlertTrendPoint(
            bucket=dt_val.strftime(fmt),
            total_events=v["total"],
            unique_alerts=v["unique"],
            duplicate_events=v["dup"],
        )
        for dt_val, v in sorted(trend_map.items(), key=lambda kv: kv[0])
    ]

    inc_trig_col = func.date_trunc(granularity, Incident.first_triggered_at)
    inc_trig_rows = (
        await db.execute(
            select(inc_trig_col.label("bucket"), func.count(Incident.id))
            .where(Incident.first_triggered_at >= since)
            .group_by(inc_trig_col)
            .order_by(inc_trig_col.asc())
        )
    ).all()
    inc_res_col = func.date_trunc(granularity, Incident.resolved_at)
    inc_res_rows = (
        await db.execute(
            select(inc_res_col.label("bucket"), func.count(Incident.id))
            .where(Incident.resolved_at.is_not(None))
            .where(Incident.resolved_at >= since)
            .group_by(inc_res_col)
            .order_by(inc_res_col.asc())
        )
    ).all()
    inc_trend_map: dict[datetime, dict[str, int]] = {}
    for dt_val, cnt in inc_trig_rows:
        inc_trend_map.setdefault(dt_val, {"triggered": 0, "resolved": 0})["triggered"] += int(cnt)
    for dt_val, cnt in inc_res_rows:
        inc_trend_map.setdefault(dt_val, {"triggered": 0, "resolved": 0})["resolved"] += int(cnt)

    incident_trends = [
        IncidentTrendPoint(
            bucket=dt_val.strftime(fmt),
            triggered_incidents=v["triggered"],
            resolved_incidents=v["resolved"],
        )
        for dt_val, v in sorted(inc_trend_map.items(), key=lambda kv: kv[0])
    ]

    # Recent incident timeline activity
    activity_rows = (
        await db.execute(
            select(
                IncidentTimeline.id,
                IncidentTimeline.incident_id,
                Incident.incident_number,
                Incident.title,
                Incident.severity,
                IncidentTimeline.action,
                IncidentTimeline.actor_type,
                IncidentTimeline.comment,
                IncidentTimeline.created_at,
            )
            .join(Incident, Incident.id == IncidentTimeline.incident_id)
            .order_by(IncidentTimeline.created_at.desc())
            .limit(12)
        )
    ).all()
    recent_activity = [
        RecentActivityOut(
            id=row[0],
            incident_id=row[1],
            incident_number=row[2],
            incident_title=row[3],
            severity=row[4],
            action=row[5],
            actor_type=row[6],
            comment=row[7],
            created_at=row[8],
        )
        for row in activity_rows
    ]

    return AnalyticsSummaryOut(
        window_hours=window_hours,
        total_incidents=total_inc,
        open_incidents=open_inc,
        critical_incidents=critical_inc,
        high_incidents=high_inc,
        warning_incidents=warning_inc,
        info_incidents=info_inc,
        resolved_incidents=resolved_inc,
        mtta_seconds=round(float(mtta_val), 2) if mtta_val is not None else None,
        mttr_seconds=mttr_avg,
        total_alerts=total_alerts,
        active_alerts=active_alerts,
        unique_alerts=unique_alerts,
        duplicate_alerts=duplicate_alerts,
        total_alert_events=total_events,
        deduplicated_events=dedup_events,
        suppressed_events=suppressed_events,
        noise_reduction_ratio=noise_ratio,
        incidents_by_severity=incidents_by_severity,
        top_noisy_alerts=top_noisy_alerts,
        service_health=service_health,
        alert_trends=alert_trends,
        incident_trends=incident_trends,
        recent_activity=recent_activity,
    )
