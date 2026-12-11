"""Operational metrics, service health, trends, insights, and MTTA/MTTR analytics aggregation."""

import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.alert import Alert, AlertEvent
from app.models.incident import Incident, IncidentTimeline
from app.models.organization import LEGACY_ORG_ID
from app.models.service import Service
from app.schemas.push import (
    AlertTrendPoint,
    AnalyticsBucket,
    AnalyticsSummaryOut,
    IncidentTrendPoint,
    RecentActivityOut,
    ServiceHealthOut,
)
from app.services.phase_g_analytics_service import (
    _truncate_bucket,
    compute_org_incident_insights,
)

_OPEN_STATUSES = ("triggered", "acknowledged", "investigating")


async def get_analytics_summary(
    db: AsyncSession,
    window_hours: int = 24,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> AnalyticsSummaryOut:
    """Compute organization-scoped operational, service health, trend, and insight metrics.

    Consolidates window KPIs, service rollups, alert counts/trends, and Phase G
    recurring/RCA insights into a single bounded set of non-overlapping queries.
    """
    since = datetime.now(UTC) - timedelta(hours=window_hours)

    # 1. Single aggregate pass over incidents created inside the lookback window
    inc_window_rows = (
        await db.execute(
            select(
                Incident.severity,
                func.count(Incident.id).label("total_cnt"),
                func.sum(case((Incident.status == "resolved", 1), else_=0)).label("resolved_cnt"),
                func.sum(
                    case(
                        (
                            Incident.acknowledged_at.is_not(None),
                            func.extract(
                                "epoch", Incident.acknowledged_at - Incident.first_triggered_at
                            ),
                        ),
                        else_=None,
                    )
                ).label("mtta_sum"),
                func.count(Incident.acknowledged_at).label("mtta_cnt"),
                func.sum(
                    case(
                        (
                            Incident.resolved_at.is_not(None),
                            func.extract(
                                "epoch", Incident.resolved_at - Incident.first_triggered_at
                            ),
                        ),
                        else_=None,
                    )
                ).label("mttr_sum"),
                func.count(Incident.resolved_at).label("mttr_cnt"),
            )
            .where(Incident.organization_id == organization_id)
            .where(Incident.created_at >= since)
            .group_by(Incident.severity)
        )
    ).all()

    total_inc = 0
    resolved_inc = 0
    mtta_sum = 0.0
    mtta_cnt = 0
    mttr_sum = 0.0
    mttr_cnt = 0
    incidents_by_severity: list[AnalyticsBucket] = []
    for sev, tot_c, res_c, a_sum, a_c, r_sum, r_c in inc_window_rows:
        tot_i = int(tot_c or 0)
        total_inc += tot_i
        resolved_inc += int(res_c or 0)
        if a_sum is not None:
            mtta_sum += float(a_sum)
        mtta_cnt += int(a_c or 0)
        if r_sum is not None:
            mttr_sum += float(r_sum)
        mttr_cnt += int(r_c or 0)
        incidents_by_severity.append(AnalyticsBucket(key=sev, count=tot_i))

    mtta_seconds = round(mtta_sum / mtta_cnt, 2) if mtta_cnt > 0 else None
    mttr_avg = round(mttr_sum / mttr_cnt, 2) if mttr_cnt > 0 else None

    # 2. Organization service catalog (reused by both health rollup and RCA insights)
    services = list(
        (
            await db.execute(
                select(Service)
                .where(Service.organization_id == organization_id)
                .order_by(Service.name.asc())
            )
        ).scalars().all()
    )
    slug_to_id = {svc.slug: svc.id for svc in services}
    service_slug_by_id = {svc.id: svc.slug for svc in services}

    # 3. Single pass over active/open incidents -> computes P1..P4 KPIs + service health together
    open_inc_rows = (
        await db.execute(
            select(
                Incident.service_id,
                Incident.severity,
                Incident.firing_alert_count,
                Incident.metadata_json,
            )
            .where(Incident.organization_id == organization_id)
            .where(Incident.status.in_(_OPEN_STATUSES))
        )
    ).all()
    open_by_sev: dict[str, int] = defaultdict(int)
    svc_stats: dict[uuid.UUID, dict[str, int]] = {}
    svc_envs: dict[uuid.UUID, set[str]] = {}
    for svc_id, sev, firing_cnt, meta_json in open_inc_rows:
        open_by_sev[sev] += 1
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

    open_inc = sum(open_by_sev.values())
    critical_inc = open_by_sev.get("P1", 0)
    high_inc = open_by_sev.get("P2", 0)
    warning_inc = open_by_sev.get("P3", 0)
    info_inc = open_by_sev.get("P4", 0)

    # 4. Single grouped query over Alert covering firing totals, window counts, top noisy, and envs
    lbl_service = Alert.labels["service"].astext
    lbl_app = Alert.labels["app"].astext
    lbl_env = Alert.labels["env"].astext
    lbl_environment = Alert.labels["environment"].astext
    alert_agg_rows = (
        await db.execute(
            select(
                Alert.alert_name,
                lbl_service.label("lbl_service"),
                lbl_app.label("lbl_app"),
                lbl_env.label("lbl_env"),
                lbl_environment.label("lbl_environment"),
                func.sum(case((Alert.status == "firing", 1), else_=0)).label("active_cnt"),
                func.sum(case((Alert.last_seen_at >= since, 1), else_=0)).label("unique_cnt"),
                func.coalesce(
                    func.sum(
                        case(
                            (Alert.last_seen_at >= since, Alert.occurrence_count),
                            else_=0,
                        )
                    ),
                    0,
                ).label("window_hits"),
            )
            .where(Alert.organization_id == organization_id)
            .where(or_(Alert.status == "firing", Alert.last_seen_at >= since))
            .group_by(
                Alert.alert_name,
                lbl_service,
                lbl_app,
                lbl_env,
                lbl_environment,
            )
        )
    ).all()

    active_alerts = 0
    unique_alerts = 0
    total_alerts = 0
    noisy_hits: dict[str, int] = defaultdict(int)
    for (
        alert_name,
        svc_lbl,
        app_lbl,
        env_lbl,
        environment_lbl,
        act_c,
        uniq_c,
        win_hits,
    ) in alert_agg_rows:
        active_alerts += int(act_c or 0)
        uniq_i = int(uniq_c or 0)
        hits_i = int(win_hits or 0)
        unique_alerts += uniq_i
        total_alerts += hits_i
        if uniq_i > 0:
            noisy_hits[alert_name] += hits_i
            svc_slug = str(svc_lbl or app_lbl or "").strip().lower()
            target_id = slug_to_id.get(svc_slug)
            if target_id is not None:
                env_val = str(env_lbl or environment_lbl or "").strip().lower()
                if env_val and env_val != "default":
                    svc_envs.setdefault(target_id, set()).add(env_val)

    duplicate_alerts = max(0, total_alerts - unique_alerts)
    top_noisy_alerts = [
        AnalyticsBucket(key=name, count=cnt)
        for name, cnt in sorted(noisy_hits.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
    ]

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

    # 5. Single AlertEvent trend query -> feeds BOTH event KPI totals & alert_trends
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
            .where(AlertEvent.organization_id == organization_id)
            .where(AlertEvent.received_at >= since)
            .group_by(bucket_col, AlertEvent.event_type)
            .order_by(bucket_col.asc())
        )
    ).all()
    event_map: dict[str, int] = defaultdict(int)
    trend_map: dict[datetime, dict[str, int]] = {}
    for dt_val, ev_type, cnt in trend_rows:
        cnt_i = int(cnt)
        event_map[ev_type] += cnt_i
        entry = trend_map.setdefault(dt_val, {"total": 0, "unique": 0, "dup": 0})
        entry["total"] += cnt_i
        if ev_type in {"received", "reopened"}:
            entry["unique"] += cnt_i
        elif ev_type == "deduplicated":
            entry["dup"] += cnt_i

    total_events = sum(event_map.values())
    dedup_events = event_map.get("deduplicated", 0)
    suppressed_events = event_map.get("suppressed", 0)
    noise_ratio = (
        round(((dedup_events + suppressed_events) / total_events) * 100.0, 2)
        if total_events > 0
        else 0.0
    )

    alert_trends = [
        AlertTrendPoint(
            bucket=dt_val.strftime(fmt),
            total_events=v["total"],
            unique_alerts=v["unique"],
            duplicate_events=v["dup"],
        )
        for dt_val, v in sorted(trend_map.items(), key=lambda kv: kv[0])
    ]

    # 6. Resolved incidents trend buckets inside window
    inc_res_col = func.date_trunc(granularity, Incident.resolved_at)
    inc_res_rows = (
        await db.execute(
            select(inc_res_col.label("bucket"), func.count(Incident.id))
            .where(Incident.organization_id == organization_id)
            .where(Incident.resolved_at.is_not(None))
            .where(Incident.resolved_at >= since)
            .group_by(inc_res_col)
            .order_by(inc_res_col.asc())
        )
    ).all()

    # 7. Recent incident timeline activity (single join query)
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
            .where(Incident.organization_id == organization_id)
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

    # 8. Single eager-loaded pass over triggered incidents -> feeds incident_trends AND insights
    window_incidents = list(
        (
            await db.execute(
                select(Incident)
                .options(selectinload(Incident.alerts))
                .where(Incident.organization_id == organization_id)
                .where(Incident.first_triggered_at >= since)
                .order_by(Incident.last_alert_at.desc())
            )
        ).scalars().all()
    )

    inc_trend_map: dict[datetime, dict[str, int]] = {}
    for inc in window_incidents:
        trig_bucket = _truncate_bucket(inc.first_triggered_at, granularity)
        inc_trend_map.setdefault(trig_bucket, {"triggered": 0, "resolved": 0})["triggered"] += 1
    for dt_val, cnt in inc_res_rows:
        utc_dt = dt_val.astimezone(UTC) if dt_val.tzinfo is not None else dt_val.replace(tzinfo=UTC)
        inc_trend_map.setdefault(utc_dt, {"triggered": 0, "resolved": 0})["resolved"] += int(cnt)

    incident_trends = [
        IncidentTrendPoint(
            bucket=dt_val.strftime(fmt),
            triggered_incidents=v["triggered"],
            resolved_incidents=v["resolved"],
        )
        for dt_val, v in sorted(inc_trend_map.items(), key=lambda kv: kv[0])
    ]

    recurring_issues, severity_trends, root_cause_summaries = await compute_org_incident_insights(
        db,
        organization_id=organization_id,
        window_hours=window_hours,
        cutoff=since,
        incidents=window_incidents,
        service_slug_by_id=service_slug_by_id,
    )

    return AnalyticsSummaryOut(
        window_hours=window_hours,
        total_incidents=total_inc,
        open_incidents=open_inc,
        critical_incidents=critical_inc,
        high_incidents=high_inc,
        warning_incidents=warning_inc,
        info_incidents=info_inc,
        resolved_incidents=resolved_inc,
        mtta_seconds=mtta_seconds,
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
        recurring_issues=recurring_issues,
        severity_trends=severity_trends,
        root_cause_summaries=root_cause_summaries,
    )
