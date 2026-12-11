"""External integrations endpoints: Prometheus status & Slack webhook configuration/testing."""

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_client_ip, get_current_user, require_roles
from app.core.config import get_settings
from app.core.event_bus import event_bus
from app.core.exceptions import AppError, NotFoundError
from app.core.rate_limit import rate_limiter
from app.db.session import get_db
from app.models.alert import Alert
from app.models.incident import Incident
from app.models.notification import ApiKey, IntegrationConfig
from app.models.service import Service
from app.models.user import User
from app.services.audit_service import record_audit_log
from app.services.slack_service import (
    DEFAULT_SLACK_EVENT_PREFS,
    dispatch_slack_for_incident,
    get_slack_metrics,
    list_recent_slack_deliveries,
    resolve_slack_runtime_config,
    upsert_slack_config,
)
from app.utils.urls import validate_outbound_webhook_url

router = APIRouter(prefix="/integrations", tags=["integrations"])

PROMETHEUS_PAYLOAD_MAPPING = [
    {
        "prometheus_field": "labels.alertname",
        "intellitriage_field": "alert_name",
        "purpose": "Canonical alert identifier",
    },
    {
        "prometheus_field": "labels.severity",
        "intellitriage_field": "severity -> P1..P4",
        "purpose": "Normalized severity & priority",
    },
    {
        "prometheus_field": "labels.service / job",
        "intellitriage_field": "service_id & correlation_key",
        "purpose": "Service catalog & correlation",
    },
    {
        "prometheus_field": "labels.instance / pod",
        "intellitriage_field": "dedup_key",
        "purpose": "Instance-level deduplication",
    },
    {
        "prometheus_field": "annotations.summary / description",
        "intellitriage_field": "incident.title / summary",
        "purpose": "Triage overview",
    },
    {
        "prometheus_field": "annotations.runbook_url",
        "intellitriage_field": "annotations.runbook_url",
        "purpose": "Validated http/https link",
    },
    {
        "prometheus_field": "startsAt / endsAt",
        "intellitriage_field": "starts_at / ends_at",
        "purpose": "UTC time proximity & auto-resolve",
    },
    {
        "prometheus_field": "fingerprint",
        "intellitriage_field": "fingerprint / dedup_key",
        "purpose": "Duplicate tracking",
    },
]


class SlackConfigUpdateRequest(BaseModel):
    webhook_url: str | None = Field(default=None, max_length=1024)
    channel_name: str = Field(default="#incidents", min_length=1, max_length=128)
    min_severity: Literal["P1", "P2", "P3", "P4"] = "P2"
    is_enabled: bool = True
    event_preferences: dict[str, bool] | None = None


class SlackSimulateRequest(BaseModel):
    incident_id: uuid.UUID | None = None
    severity: Literal["P1", "P2", "P3", "P4"] = "P1"
    title: str = "Simulated Slack Notification: Checkout 5xx Surge"
    services: list[str] = Field(default_factory=lambda: ["checkout-api", "postgres-primary"])
    alert_count: int = Field(default=4, ge=1, le=500)


@router.get("/status")
async def get_integrations_status(
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return live Prometheus ingestion telemetry and Slack notification configuration status."""
    active_keys = int(
        (
            await db.execute(
                select(func.count(ApiKey.id)).where(ApiKey.is_active.is_(True))
            )
        ).scalar_one()
    )
    prom_alerts = int(
        (
            await db.execute(
                select(func.count(Alert.id)).where(Alert.source == "prometheus")
            )
        ).scalar_one()
    )
    last_prom_at = (
        await db.execute(
            select(Alert.last_seen_at)
            .where(Alert.source == "prometheus")
            .order_by(Alert.last_seen_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    slack_cfg = await resolve_slack_runtime_config(db)
    slack_stats = await get_slack_metrics(db)

    prom_status = (
        "connected"
        if prom_alerts > 0
        else ("ready" if active_keys > 0 else "unconfigured")
    )

    return {
        "prometheus": {
            "status": prom_status,
            "active_api_keys": active_keys,
            "ingested_alerts": prom_alerts,
            "last_received_at": last_prom_at.isoformat() if last_prom_at else None,
            "webhook_endpoint": "/api/v1/alerts/webhook",
            "metrics_endpoint": "/metrics",
            "payload_mapping": PROMETHEUS_PAYLOAD_MAPPING,
        },
        "slack": {
            "configured": slack_cfg["configured"],
            "source": slack_cfg["source"],
            "is_enabled": slack_cfg["is_enabled"],
            "masked_webhook_url": slack_cfg.get("masked_webhook_url"),
            "channel_name": slack_cfg["channel_name"],
            "min_severity": slack_cfg["min_severity"],
            "event_preferences": slack_cfg.get(
                "event_preferences", dict(DEFAULT_SLACK_EVENT_PREFS)
            ),
            "total_sent": slack_stats["total_sent"],
            "last_sent_at": slack_stats["last_sent_at"],
        },
    }


@router.put("/slack")
async def update_slack_config(
    payload: SlackConfigUpdateRequest,
    request: Request,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    settings = get_settings()
    if payload.webhook_url and payload.webhook_url.strip():
        if not validate_outbound_webhook_url(
            payload.webhook_url, allowed_hosts=settings.SLACK_ALLOWED_HOSTS
        ):
            raise AppError(
                "Slack webhook URL must use https:// on an approved public Slack host "
                "(SSRF protected)"
            )

    row = await upsert_slack_config(
        db,
        webhook_url=payload.webhook_url,
        channel_name=payload.channel_name,
        min_severity=payload.min_severity,
        is_enabled=payload.is_enabled,
        event_preferences=payload.event_preferences,
    )
    await record_audit_log(
        db,
        actor_user_id=actor.id,
        actor_ip=get_client_ip(request),
        action="integration.slack.updated",
        resource_type="integration_config",
        resource_id=str(row.id),
        changes={"channel": row.channel_name, "is_enabled": row.is_enabled},
    )
    await db.commit()
    cfg = await resolve_slack_runtime_config(db)
    return {
        "configured": cfg["configured"],
        "source": cfg["source"],
        "is_enabled": cfg["is_enabled"],
        "masked_webhook_url": cfg.get("masked_webhook_url"),
        "channel_name": cfg["channel_name"],
        "min_severity": cfg["min_severity"],
        "event_preferences": cfg.get("event_preferences", dict(DEFAULT_SLACK_EVENT_PREFS)),
    }


@router.get("/slack/deliveries")
async def get_slack_deliveries(
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return recent sanitized Slack notification delivery logs."""
    return await list_recent_slack_deliveries(db, limit=15)


@router.delete("/slack")
async def disable_slack_config(
    request: Request,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    row = (
        await db.execute(select(IntegrationConfig).where(IntegrationConfig.provider == "slack"))
    ).scalar_one_or_none()
    if row is not None:
        row.webhook_url_encrypted = None
        row.is_enabled = False
        await record_audit_log(
            db,
            actor_user_id=actor.id,
            actor_ip=get_client_ip(request),
            action="integration.slack.disabled",
            resource_type="integration_config",
            resource_id=str(row.id),
        )
        await db.commit()
    return {"status": "disabled"}


async def _load_incident_context(
    db: AsyncSession,
    req: SlackSimulateRequest,
) -> dict[str, Any]:
    if req.incident_id is not None:
        inc = (
            await db.execute(select(Incident).where(Incident.id == req.incident_id))
        ).scalar_one_or_none()
        if inc is None:
            raise NotFoundError("Incident not found")
        svc_slug = None
        if inc.service_id:
            svc_slug = (
                await db.execute(select(Service.slug).where(Service.id == inc.service_id))
            ).scalar_one_or_none()
        return {
            "incident_id": inc.id,
            "incident_number": inc.incident_number,
            "title": inc.title,
            "summary": inc.summary,
            "severity": inc.severity,
            "status": inc.status,
            "services": [svc_slug] if svc_slug else ["unassigned"],
            "alert_count": inc.alert_count,
            "firing_alert_count": inc.firing_alert_count,
        }

    return {
        "incident_id": uuid.uuid4(),
        "incident_number": 9999,
        "title": req.title,
        "summary": "Preview generated by IntelliTriage Slack Notification Simulator.",
        "severity": req.severity,
        "status": "triggered",
        "services": req.services,
        "alert_count": req.alert_count,
        "firing_alert_count": req.alert_count,
    }


@router.post("/slack/test")
async def test_slack_integration(
    req: SlackSimulateRequest,
    actor: User = Depends(require_roles("admin", "responder")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Send a real Slack test notification when configured, or return simulated fallback."""
    await rate_limiter.check(f"slack_test:{actor.id}", limit=20, window_seconds=60)
    ctx = await _load_incident_context(db, req)
    result = await dispatch_slack_for_incident(
        db,
        incident_id=ctx["incident_id"],
        incident_number=ctx["incident_number"],
        title=ctx["title"],
        summary=ctx["summary"],
        severity=ctx["severity"],
        status=ctx["status"],
        affected_services=ctx["services"],
        alert_count=ctx["alert_count"],
        firing_alert_count=ctx["firing_alert_count"],
        event_type="test",
        force_simulate=False,
        allow_duplicate=True,
    )
    await event_bus.publish_in_tx(
        db,
        "slack.delivery.updated",
        {
            "incident_id": str(ctx["incident_id"]),
            "event_type": "test",
            "mode": result.get("mode"),
            "delivered": bool(result.get("delivered")),
            "severity": ctx["severity"],
        },
    )
    await db.commit()
    return result


@router.post("/slack/simulate")
async def simulate_slack_notification(
    req: SlackSimulateRequest,
    actor: User = Depends(require_roles("admin", "responder")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Preview exact Slack Block Kit payload without requiring Slack webhook credentials."""
    await rate_limiter.check(f"slack_sim:{actor.id}", limit=30, window_seconds=60)
    ctx = await _load_incident_context(db, req)
    result = await dispatch_slack_for_incident(
        db,
        incident_id=ctx["incident_id"],
        incident_number=ctx["incident_number"],
        title=ctx["title"],
        summary=ctx["summary"],
        severity=ctx["severity"],
        status=ctx["status"],
        affected_services=ctx["services"],
        alert_count=ctx["alert_count"],
        firing_alert_count=ctx["firing_alert_count"],
        event_type="simulated",
        force_simulate=True,
        allow_duplicate=True,
    )
    await event_bus.publish_in_tx(
        db,
        "slack.delivery.updated",
        {
            "incident_id": str(ctx["incident_id"]),
            "event_type": "simulated",
            "mode": result.get("mode"),
            "delivered": False,
            "severity": ctx["severity"],
        },
    )
    await db.commit()
    return result
