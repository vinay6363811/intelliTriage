"""External integrations endpoints: Prometheus status & Slack webhook configuration/testing."""

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantContext, get_client_ip, get_tenant_context, require_tenant_roles
from app.core.config import get_settings
from app.core.event_bus import event_bus
from app.core.exceptions import AppError, NotFoundError
from app.core.rate_limit import rate_limiter
from app.db.session import get_db
from app.models.alert import Alert
from app.models.incident import Incident
from app.models.notification import ApiKey, IntegrationConfig
from app.models.organization import LEGACY_ORG_SLUG
from app.models.service import Service
from app.schemas.auth import ApiKeyCreate
from app.schemas.integrations import (
    CredentialRotateRequest,
    CredentialToggleRequest,
    IntegrationCredentialCreatedOut,
    IntegrationCredentialOut,
    IntegrationDeliveryListOut,
    PrometheusConfigUpdateRequest,
    PrometheusConnectionTestOut,
    PrometheusConnectionTestRequest,
    PrometheusIntegrationOverviewOut,
)
from app.services.audit_service import record_audit_log
from app.services.integration_portal_service import (
    PROMETHEUS_PAYLOAD_MAPPING,
    _is_real_async_session,
    compute_prometheus_workspace_metrics,
    create_prometheus_credential,
    get_prometheus_integration_overview,
    list_prometheus_deliveries,
    revoke_prometheus_credential,
    rotate_prometheus_credential,
    test_prometheus_connection,
    toggle_prometheus_credential,
    update_prometheus_integration_config,
)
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
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return live Prometheus ingestion telemetry and Slack notification configuration status."""
    active_keys = int(
        (
            await db.execute(
                select(func.count(ApiKey.id))
                .where(ApiKey.organization_id == tenant.organization_id)
                .where(ApiKey.is_active.is_(True))
            )
        ).scalar_one()
    )
    if _is_real_async_session(db):
        metrics = await compute_prometheus_workspace_metrics(
            db, organization_id=tenant.organization_id
        )
        prom_alerts = metrics.ingested_alerts
        firing_alerts = metrics.firing_alerts
        total_occurrences = metrics.total_alert_occurrences
        duplicate_suppressed = metrics.duplicate_alerts_suppressed
        open_incidents = metrics.open_incidents
        last_prom_at = metrics.last_alert_at
        prom_cfg = (
            await db.execute(
                select(IntegrationConfig).where(
                    IntegrationConfig.organization_id == tenant.organization_id,
                    IntegrationConfig.provider == "prometheus",
                )
            )
        ).scalar_one_or_none()
    else:
        prom_alerts = int(
            (
                await db.execute(
                    select(func.count(Alert.id))
                    .where(Alert.organization_id == tenant.organization_id)
                    .where(Alert.source == "prometheus")
                )
            ).scalar_one()
        )
        last_prom_at = (
            await db.execute(
                select(Alert.last_seen_at)
                .where(Alert.organization_id == tenant.organization_id)
                .where(Alert.source == "prometheus")
                .order_by(Alert.last_seen_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        firing_alerts = prom_alerts
        total_occurrences = prom_alerts
        duplicate_suppressed = 0
        open_incidents = 0
        prom_cfg = None

    slack_cfg = await resolve_slack_runtime_config(db, organization_id=tenant.organization_id)
    slack_stats = await get_slack_metrics(db, organization_id=tenant.organization_id)

    is_prom_enabled = True if prom_cfg is None else bool(prom_cfg.is_enabled)
    if not is_prom_enabled:
        prom_status = "disabled"
    elif prom_alerts > 0:
        prom_status = "connected"
    elif active_keys > 0:
        prom_status = "ready"
    else:
        prom_status = "unconfigured"

    org_slug = getattr(tenant.organization, "slug", None) or LEGACY_ORG_SLUG
    last_delivery_at = (
        prom_cfg.last_delivery_at if prom_cfg and prom_cfg.last_delivery_at else last_prom_at
    )

    return {
        "prometheus": {
            "status": prom_status,
            "is_enabled": is_prom_enabled,
            "organization_slug": org_slug,
            "active_api_keys": active_keys,
            "ingested_alerts": prom_alerts,
            "firing_alerts": firing_alerts,
            "total_alert_occurrences": total_occurrences,
            "duplicate_alerts_suppressed": duplicate_suppressed,
            "open_incidents": open_incidents,
            "last_received_at": last_delivery_at.isoformat() if last_delivery_at else None,
            "last_error_at": (
                prom_cfg.last_error_at.isoformat()
                if prom_cfg and prom_cfg.last_error_at
                else None
            ),
            "last_error_message": prom_cfg.last_error_message if prom_cfg else None,
            "webhook_endpoint": f"/api/v1/webhooks/prometheus/{org_slug}",
            "legacy_webhook_endpoint": "/api/v1/alerts/webhook",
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


def _resolve_org_identity(tenant: TenantContext) -> tuple[str, str]:
    org_name = (
        tenant.organization.name if tenant.organization is not None else "Default Organization"
    )
    org_slug = tenant.organization.slug if tenant.organization is not None else LEGACY_ORG_SLUG
    return org_name, org_slug


def _portal_base_url(request: Request) -> str:
    settings = get_settings()
    if settings.DASHBOARD_BASE_URL:
        return settings.DASHBOARD_BASE_URL.rstrip("/")
    return str(request.base_url).rstrip("/")


@router.get("/prometheus", response_model=PrometheusIntegrationOverviewOut)
async def get_prometheus_portal(
    request: Request,
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> PrometheusIntegrationOverviewOut:
    """Return organization-scoped Prometheus status, webhook URL, credentials, and telemetry."""
    org_name, org_slug = _resolve_org_identity(tenant)
    return await get_prometheus_integration_overview(
        db,
        organization_id=tenant.organization_id,
        org_name=org_name,
        org_slug=org_slug,
        base_url=_portal_base_url(request),
    )


@router.put("/prometheus", response_model=PrometheusIntegrationOverviewOut)
async def update_prometheus_portal_config(
    payload: PrometheusConfigUpdateRequest,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> PrometheusIntegrationOverviewOut:
    """Enable or disable Prometheus integration ingestion for the active organization."""
    await rate_limiter.check(f"prom_cfg:{tenant.organization_id}", limit=20, window_seconds=60)
    await update_prometheus_integration_config(
        db,
        organization_id=tenant.organization_id,
        is_enabled=payload.is_enabled,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )
    org_name, org_slug = _resolve_org_identity(tenant)
    return await get_prometheus_integration_overview(
        db,
        organization_id=tenant.organization_id,
        org_name=org_name,
        org_slug=org_slug,
        base_url=_portal_base_url(request),
    )


@router.post(
    "/prometheus/credentials",
    response_model=IntegrationCredentialCreatedOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_prometheus_credential_route(
    payload: ApiKeyCreate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> IntegrationCredentialCreatedOut:
    """Create a cryptographically secure copy-once credential bound to `tenant.organization_id`."""
    await rate_limiter.check(
        f"prom_cred_create:{tenant.organization_id}", limit=20, window_seconds=60
    )
    return await create_prometheus_credential(
        db,
        organization_id=tenant.organization_id,
        payload=payload,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )


@router.patch("/prometheus/credentials/{key_id}", response_model=IntegrationCredentialOut)
async def toggle_prometheus_credential_route(
    key_id: uuid.UUID,
    payload: CredentialToggleRequest,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> IntegrationCredentialOut:
    """Enable or disable an organization-scoped integration credential."""
    await rate_limiter.check(f"prom_cred_upd:{tenant.organization_id}", limit=30, window_seconds=60)
    return await toggle_prometheus_credential(
        db,
        organization_id=tenant.organization_id,
        key_id=key_id,
        is_active=payload.is_active,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )


@router.post(
    "/prometheus/credentials/{key_id}/rotate",
    response_model=IntegrationCredentialCreatedOut,
)
async def rotate_prometheus_credential_route(
    key_id: uuid.UUID,
    payload: CredentialRotateRequest,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> IntegrationCredentialCreatedOut:
    """Rotate an existing credential into a new copy-once credential bound to the same org."""
    await rate_limiter.check(f"prom_cred_rot:{tenant.organization_id}", limit=20, window_seconds=60)
    return await rotate_prometheus_credential(
        db,
        organization_id=tenant.organization_id,
        key_id=key_id,
        payload=payload,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )


@router.delete("/prometheus/credentials/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_prometheus_credential_route(
    key_id: uuid.UUID,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Permanently revoke an organization-scoped integration credential."""
    await rate_limiter.check(f"prom_cred_del:{tenant.organization_id}", limit=30, window_seconds=60)
    await revoke_prometheus_credential(
        db,
        organization_id=tenant.organization_id,
        key_id=key_id,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )


@router.get("/prometheus/deliveries", response_model=IntegrationDeliveryListOut)
async def get_prometheus_deliveries_route(
    limit: int = Query(default=25, ge=1, le=100),
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> IntegrationDeliveryListOut:
    """Return recent webhook delivery logs scoped exclusively to `tenant.organization_id`."""
    return await list_prometheus_deliveries(
        db,
        organization_id=tenant.organization_id,
        limit=limit,
    )


@router.post("/prometheus/test", response_model=PrometheusConnectionTestOut)
async def test_prometheus_connection_route(
    payload: PrometheusConnectionTestRequest,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> PrometheusConnectionTestOut:
    """Safely verify organization Prometheus config, active credential health & v4 payload."""
    await rate_limiter.check(f"prom_test:{tenant.user.id}", limit=20, window_seconds=60)
    _, org_slug = _resolve_org_identity(tenant)
    return await test_prometheus_connection(
        db,
        organization_id=tenant.organization_id,
        org_slug=org_slug,
        base_url=_portal_base_url(request),
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
        api_key_id=payload.api_key_id,
    )


@router.put("/slack")
async def update_slack_config(
    payload: SlackConfigUpdateRequest,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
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
        organization_id=tenant.organization_id,
        webhook_url=payload.webhook_url,
        channel_name=payload.channel_name,
        min_severity=payload.min_severity,
        is_enabled=payload.is_enabled,
        event_preferences=payload.event_preferences,
    )
    await record_audit_log(
        db,
        organization_id=tenant.organization_id,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
        action="integration.slack.updated",
        resource_type="integration_config",
        resource_id=str(row.id),
        changes={"channel": row.channel_name, "is_enabled": row.is_enabled},
    )
    await db.commit()
    cfg = await resolve_slack_runtime_config(db, organization_id=tenant.organization_id)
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
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return recent sanitized Slack notification delivery logs."""
    return await list_recent_slack_deliveries(
        db,
        limit=15,
        organization_id=tenant.organization_id,
    )


@router.delete("/slack")
async def disable_slack_config(
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    row = (
        await db.execute(
            select(IntegrationConfig).where(
                IntegrationConfig.organization_id == tenant.organization_id,
                IntegrationConfig.provider == "slack",
            )
        )
    ).scalar_one_or_none()
    if row is not None:
        row.webhook_url_encrypted = None
        row.is_enabled = False
        await record_audit_log(
            db,
            organization_id=tenant.organization_id,
            actor_user_id=tenant.user.id,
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
    *,
    organization_id: uuid.UUID,
) -> dict[str, Any]:
    if req.incident_id is not None:
        inc = (
            await db.execute(
                select(Incident).where(
                    Incident.id == req.incident_id,
                    Incident.organization_id == organization_id,
                )
            )
        ).scalar_one_or_none()
        if inc is None:
            raise NotFoundError("Incident not found")
        svc_slug = None
        if inc.service_id:
            svc_slug = (
                await db.execute(
                    select(Service.slug).where(
                        Service.id == inc.service_id,
                        Service.organization_id == organization_id,
                    )
                )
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
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Send a real Slack test notification when configured, or return simulated fallback."""
    await rate_limiter.check(f"slack_test:{tenant.user.id}", limit=20, window_seconds=60)
    ctx = await _load_incident_context(db, req, organization_id=tenant.organization_id)
    result = await dispatch_slack_for_incident(
        db,
        organization_id=tenant.organization_id,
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
            "organization_id": str(tenant.organization_id),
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
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Preview exact Slack Block Kit payload without requiring Slack webhook credentials."""
    await rate_limiter.check(f"slack_sim:{tenant.user.id}", limit=30, window_seconds=60)
    ctx = await _load_incident_context(db, req, organization_id=tenant.organization_id)
    result = await dispatch_slack_for_incident(
        db,
        organization_id=tenant.organization_id,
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
            "organization_id": str(tenant.organization_id),
            "incident_id": str(ctx["incident_id"]),
            "event_type": "simulated",
            "mode": result.get("mode"),
            "delivered": False,
            "severity": ctx["severity"],
        },
    )
    await db.commit()
    return result
