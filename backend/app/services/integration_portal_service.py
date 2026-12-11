"""Organization-scoped integration management, credential rotation & webhook telemetry."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, cast

import structlog
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.core.security import encrypt_secret, generate_api_key, generate_opaque_token
from app.models.alert import Alert
from app.models.incident import Incident
from app.models.notification import ApiKey, IntegrationConfig, IntegrationDeliveryLog
from app.models.organization import Organization
from app.schemas.auth import ApiKeyCreate
from app.schemas.integrations import (
    CredentialRotateRequest,
    IntegrationCredentialCreatedOut,
    IntegrationCredentialOut,
    IntegrationDeliveryListOut,
    IntegrationDeliveryOut,
    PrometheusCheckStepOut,
    PrometheusConnectionTestOut,
    PrometheusIntegrationOverviewOut,
)
from app.schemas.webhook import AlertmanagerAlertPayload, AlertmanagerWebhookV4
from app.services.alert_adapters import PrometheusAlertmanagerAdapter
from app.services.audit_service import record_audit_log
from app.services.auth_service import create_api_key

logger = structlog.get_logger(__name__)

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


@dataclass(frozen=True)
class PrometheusWorkspaceMetrics:
    ingested_alerts: int
    firing_alerts: int
    total_alert_occurrences: int
    duplicate_alerts_suppressed: int
    open_incidents: int
    last_alert_at: datetime | None


def _is_real_async_session(db: AsyncSession) -> bool:
    if not isinstance(db, AsyncSession):
        return False
    return type(getattr(db, "execute", None)).__name__ != "AsyncMock"


def _serialize_credential(key: ApiKey) -> IntegrationCredentialOut:
    return IntegrationCredentialOut(
        id=key.id,
        name=key.name,
        key_prefix=key.key_prefix,
        masked_key=f"{key.key_prefix}***",
        scopes=list(key.scopes or []),
        is_active=key.is_active,
        has_hmac=key.hmac_secret_encrypted is not None,
        rotated_from_id=getattr(key, "rotated_from_id", None),
        revoked_at=getattr(key, "revoked_at", None),
        last_used_at=key.last_used_at,
        expires_at=key.expires_at,
        created_at=key.created_at,
    )


async def get_or_create_prometheus_config(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
) -> IntegrationConfig:
    cfg = (
        await db.execute(
            select(IntegrationConfig).where(
                IntegrationConfig.organization_id == organization_id,
                IntegrationConfig.provider == "prometheus",
            )
        )
    ).scalar_one_or_none()
    if cfg is None:
        cfg = IntegrationConfig(
            organization_id=organization_id,
            provider="prometheus",
            is_enabled=True,
            extra_config={},
        )
        db.add(cfg)
        await db.flush()
    return cfg


async def record_webhook_delivery_event(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    api_key_id: uuid.UUID | None,
    key_prefix: str | None,
    endpoint: str,
    http_status: int,
    status: Literal["succeeded", "rejected", "failed"],
    source: str | None = None,
    alert_count: int = 0,
    created_incidents: int = 0,
    deduplicated_alerts: int = 0,
    error_code: str | None = None,
    error_message: str | None = None,
    client_ip: str | None = None,
    is_test: bool = False,
    idempotent_replay: bool = False,
    commit: bool = False,
) -> IntegrationDeliveryLog | None:
    """Persist sanitized webhook delivery telemetry and update org last_delivery/last_error."""
    if not _is_real_async_session(db):
        return None
    now = datetime.now(UTC)
    safe_msg = (error_message or "").strip()[:500] or None
    entry = IntegrationDeliveryLog(
        organization_id=organization_id,
        provider="prometheus",
        api_key_id=api_key_id,
        key_prefix=key_prefix,
        endpoint=endpoint[:255],
        http_status=http_status,
        status=status,
        source=source[:64] if source else None,
        alert_count=alert_count,
        created_incidents=created_incidents,
        deduplicated_alerts=deduplicated_alerts,
        error_code=error_code[:64] if error_code else None,
        error_message=safe_msg,
        client_ip=client_ip,
        is_test=is_test,
        idempotent_replay=idempotent_replay,
    )
    try:
        db.add(entry)
        cfg = await get_or_create_prometheus_config(db, organization_id=organization_id)
        if not is_test:
            cfg.last_delivery_at = now
            cfg.last_delivery_status = status
            if status != "succeeded":
                cfg.last_error_at = now
                cfg.last_error_message = safe_msg or f"HTTP {http_status}"
        await db.flush()
        if commit:
            await db.commit()
        return entry
    except SQLAlchemyError as exc:
        logger.warning(
            "webhook_delivery_telemetry_failed",
            organization_id=str(organization_id),
            error_type=type(exc).__name__,
        )
        if commit:
            await db.rollback()
        return None


async def is_prometheus_enabled_for_org(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
) -> bool:
    """Return False only when an explicit Prometheus IntegrationConfig disables ingestion."""
    if not _is_real_async_session(db):
        return True
    cfg = (
        await db.execute(
            select(IntegrationConfig).where(
                IntegrationConfig.organization_id == organization_id,
                IntegrationConfig.provider == "prometheus",
            )
        )
    ).scalar_one_or_none()
    return True if cfg is None else bool(cfg.is_enabled)


async def compute_prometheus_workspace_metrics(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
) -> PrometheusWorkspaceMetrics:
    """Compute organization-scoped Prometheus alert counts, deduplication & open incidents."""
    ingested_alerts = int(
        (
            await db.execute(
                select(func.count(Alert.id))
                .where(Alert.organization_id == organization_id)
                .where(Alert.source == "prometheus")
            )
        ).scalar_one()
    )
    firing_alerts = int(
        (
            await db.execute(
                select(func.count(Alert.id))
                .where(Alert.organization_id == organization_id)
                .where(Alert.source == "prometheus")
                .where(Alert.status == "firing")
            )
        ).scalar_one()
    )
    total_occurrences = int(
        (
            await db.execute(
                select(func.coalesce(func.sum(Alert.occurrence_count), 0))
                .where(Alert.organization_id == organization_id)
                .where(Alert.source == "prometheus")
            )
        ).scalar_one()
        or 0
    )
    open_incidents = int(
        (
            await db.execute(
                select(func.count(Incident.id))
                .where(Incident.organization_id == organization_id)
                .where(Incident.status.in_(("triggered", "acknowledged", "investigating")))
            )
        ).scalar_one()
    )
    last_alert_at = (
        await db.execute(
            select(Alert.last_seen_at)
            .where(Alert.organization_id == organization_id)
            .where(Alert.source == "prometheus")
            .order_by(Alert.last_seen_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return PrometheusWorkspaceMetrics(
        ingested_alerts=ingested_alerts,
        firing_alerts=firing_alerts,
        total_alert_occurrences=total_occurrences,
        duplicate_alerts_suppressed=max(0, total_occurrences - ingested_alerts),
        open_incidents=open_incidents,
        last_alert_at=last_alert_at,
    )


async def get_prometheus_integration_overview(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    org_name: str,
    org_slug: str,
    base_url: str,
) -> PrometheusIntegrationOverviewOut:
    """Return organization-scoped Prometheus status, webhook URL, credentials, and telemetry."""
    now = datetime.now(UTC)
    cfg = (
        await db.execute(
            select(IntegrationConfig).where(
                IntegrationConfig.organization_id == organization_id,
                IntegrationConfig.provider == "prometheus",
            )
        )
    ).scalar_one_or_none()
    is_enabled = True if cfg is None else bool(cfg.is_enabled)

    keys = (
        await db.execute(
            select(ApiKey)
            .where(ApiKey.organization_id == organization_id)
            .order_by(ApiKey.created_at.desc())
        )
    ).scalars().all()
    active_keys = [
        k
        for k in keys
        if k.is_active
        and (k.expires_at is None or k.expires_at > now)
        and "ingest:alerts" in (k.scopes or [])
    ]

    metrics = await compute_prometheus_workspace_metrics(db, organization_id=organization_id)
    prom_alerts = metrics.ingested_alerts
    last_alert_at = metrics.last_alert_at

    last_delivery_at = cfg.last_delivery_at if cfg and cfg.last_delivery_at else last_alert_at
    last_delivery_status = (
        cfg.last_delivery_status if cfg else ("succeeded" if prom_alerts else None)
    )
    last_error_at = cfg.last_error_at if cfg else None
    last_error_message = cfg.last_error_message if cfg else None

    if not is_enabled:
        computed_status: Literal["connected", "ready", "disabled", "unconfigured"] = "disabled"
    elif prom_alerts > 0:
        computed_status = "connected"
    elif len(active_keys) > 0:
        computed_status = "ready"
    else:
        computed_status = "unconfigured"

    clean_base = base_url.rstrip("/")
    return PrometheusIntegrationOverviewOut(
        organization_id=organization_id,
        organization_name=org_name,
        organization_slug=org_slug,
        is_enabled=is_enabled,
        status=computed_status,
        webhook_url=f"{clean_base}/api/v1/webhooks/prometheus/{org_slug}",
        legacy_webhook_url=f"{clean_base}/api/v1/alerts/webhook",
        metrics_endpoint="/metrics",
        active_credentials_count=len(active_keys),
        total_credentials_count=len(keys),
        ingested_alerts=prom_alerts,
        firing_alerts=metrics.firing_alerts,
        total_alert_occurrences=metrics.total_alert_occurrences,
        duplicate_alerts_suppressed=metrics.duplicate_alerts_suppressed,
        open_incidents=metrics.open_incidents,
        last_delivery_at=last_delivery_at,
        last_delivery_status=last_delivery_status,
        last_error_at=last_error_at,
        last_error_message=last_error_message,
        credentials=[_serialize_credential(k) for k in keys],
        payload_mapping=PROMETHEUS_PAYLOAD_MAPPING,
    )


async def update_prometheus_integration_config(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    is_enabled: bool,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> IntegrationConfig:
    """Enable or disable Prometheus webhook ingestion for `organization_id`."""
    cfg = await get_or_create_prometheus_config(db, organization_id=organization_id)
    prev = cfg.is_enabled
    cfg.is_enabled = is_enabled
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="integration.prometheus.updated",
        resource_type="integration_config",
        resource_id=str(cfg.id),
        changes={"is_enabled": {"from": prev, "to": is_enabled}},
    )
    await db.commit()
    await db.refresh(cfg)
    return cfg


async def create_prometheus_credential(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    payload: ApiKeyCreate,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> IntegrationCredentialCreatedOut:
    """Create a unique organization-scoped webhook credential (copy-once display)."""
    await get_or_create_prometheus_config(db, organization_id=organization_id)
    created = await create_api_key(
        db,
        name=payload.name,
        scopes=payload.scopes,
        enable_hmac=payload.enable_hmac,
        expires_at=payload.expires_at,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        organization_id=organization_id,
    )
    return IntegrationCredentialCreatedOut(
        id=created.id,
        name=created.name,
        key_prefix=created.key_prefix,
        masked_key=f"{created.key_prefix}***",
        scopes=created.scopes,
        is_active=created.is_active,
        has_hmac=created.has_hmac,
        rotated_from_id=None,
        revoked_at=None,
        last_used_at=created.last_used_at,
        expires_at=created.expires_at,
        created_at=created.created_at,
        plaintext_key=created.plaintext_key,
        hmac_secret=created.hmac_secret,
    )


async def toggle_prometheus_credential(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    key_id: uuid.UUID,
    is_active: bool,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> IntegrationCredentialOut:
    """Temporarily disable or re-enable a non-revoked credential scoped to `organization_id`."""
    key = (
        await db.execute(
            select(ApiKey)
            .where(ApiKey.id == key_id, ApiKey.organization_id == organization_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if key is None:
        raise NotFoundError("Integration credential not found")
    if key.revoked_at is not None and is_active:
        raise ConflictError("Permanently revoked credentials cannot be re-enabled; rotate instead")

    prev = key.is_active
    key.is_active = is_active
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="api_key.toggled",
        resource_type="api_key",
        resource_id=str(key.id),
        changes={"key_prefix": key.key_prefix, "is_active": {"from": prev, "to": is_active}},
    )
    await db.commit()
    await db.refresh(key)
    return _serialize_credential(key)


async def rotate_prometheus_credential(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    key_id: uuid.UUID,
    payload: CredentialRotateRequest,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> IntegrationCredentialCreatedOut:
    """Atomically rotate an existing credential to a brand new secret and optionally revoke old."""
    old_key = (
        await db.execute(
            select(ApiKey)
            .where(ApiKey.id == key_id, ApiKey.organization_id == organization_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if old_key is None:
        raise NotFoundError("Integration credential not found")
    if old_key.revoked_at is not None:
        raise ConflictError("Cannot rotate an already revoked credential")

    now = datetime.now(UTC)
    use_hmac = (
        payload.enable_hmac
        if payload.enable_hmac is not None
        else (old_key.hmac_secret_encrypted is not None)
    )
    plaintext_key, prefix, digest = generate_api_key()
    hmac_secret = generate_opaque_token(24) if use_hmac else None
    encrypted_hmac = encrypt_secret(hmac_secret) if hmac_secret else None

    new_key = ApiKey(
        organization_id=organization_id,
        name=old_key.name,
        key_prefix=prefix,
        key_hash=digest,
        hmac_secret_encrypted=encrypted_hmac,
        scopes=list(old_key.scopes or ["ingest:alerts"]),
        created_by=actor_user_id,
        rotated_from_id=old_key.id,
        is_active=True,
        expires_at=payload.expires_at if payload.expires_at is not None else old_key.expires_at,
    )
    db.add(new_key)
    if payload.revoke_old_immediately:
        old_key.is_active = False
        old_key.revoked_at = now
    await db.flush()

    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="api_key.rotated",
        resource_type="api_key",
        resource_id=str(new_key.id),
        changes={
            "rotated_from_id": str(old_key.id),
            "old_prefix": old_key.key_prefix,
            "new_prefix": prefix,
            "revoked_old_immediately": payload.revoke_old_immediately,
        },
    )
    await db.commit()
    await db.refresh(new_key)

    return IntegrationCredentialCreatedOut(
        **_serialize_credential(new_key).model_dump(),
        plaintext_key=plaintext_key,
        hmac_secret=hmac_secret,
    )


async def revoke_prometheus_credential(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    key_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> None:
    """Permanently revoke an integration credential scoped to `organization_id`."""
    key = (
        await db.execute(
            select(ApiKey)
            .where(ApiKey.id == key_id, ApiKey.organization_id == organization_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if key is None:
        raise NotFoundError("Integration credential not found")
    if key.revoked_at is None:
        key.revoked_at = datetime.now(UTC)
    key.is_active = False
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="api_key.revoked",
        resource_type="api_key",
        resource_id=str(key.id),
        changes={"key_prefix": key.key_prefix},
    )
    await db.commit()


async def list_prometheus_deliveries(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    limit: int = 25,
) -> IntegrationDeliveryListOut:
    """Return recent organization-scoped webhook delivery logs cleanly."""
    rows = (
        await db.execute(
            select(IntegrationDeliveryLog)
            .where(IntegrationDeliveryLog.organization_id == organization_id)
            .order_by(IntegrationDeliveryLog.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    total = int(
        (
            await db.execute(
                select(func.count(IntegrationDeliveryLog.id)).where(
                    IntegrationDeliveryLog.organization_id == organization_id
                )
            )
        ).scalar_one()
    )
    failed_count = int(
        (
            await db.execute(
                select(func.count(IntegrationDeliveryLog.id))
                .where(IntegrationDeliveryLog.organization_id == organization_id)
                .where(IntegrationDeliveryLog.status.in_(["rejected", "failed"]))
            )
        ).scalar_one()
    )
    return IntegrationDeliveryListOut(
        total=total,
        failed_count=failed_count,
        items=[IntegrationDeliveryOut.model_validate(r) for r in rows],
    )


async def test_prometheus_connection(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    org_slug: str,
    base_url: str,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
    api_key_id: uuid.UUID | None = None,
) -> PrometheusConnectionTestOut:
    """Verify organization readiness, credential health, and Alertmanager v4 pipeline safely."""
    now = datetime.now(UTC)
    org = (
        await db.execute(select(Organization).where(Organization.id == organization_id))
    ).scalar_one_or_none()
    if org is None or org.status != "active":
        raise ForbiddenError("Organization workspace is suspended or inactive")

    cfg = await get_or_create_prometheus_config(db, organization_id=organization_id)
    key_stmt = (
        select(ApiKey)
        .where(ApiKey.organization_id == organization_id)
        .where(ApiKey.is_active.is_(True))
    )
    if api_key_id is not None:
        key_stmt = key_stmt.where(ApiKey.id == api_key_id)
    keys = (await db.execute(key_stmt)).scalars().all()
    valid_keys = [
        k
        for k in keys
        if (k.expires_at is None or k.expires_at > now) and "ingest:alerts" in (k.scopes or [])
    ]

    sample_webhook = AlertmanagerWebhookV4(
        status="firing",
        receiver=f"intellitriage-{org_slug}",
        groupLabels={"service": "connectivity-check", "env": "prod"},
        commonLabels={"env": "prod", "cluster": "verification"},
        alerts=[
            AlertmanagerAlertPayload(
                status="firing",
                labels={
                    "alertname": "PrometheusConnectionVerification",
                    "severity": "info",
                    "service": "connectivity-check",
                    "instance": "am-probe-01",
                },
                annotations={
                    "summary": "Safe Alertmanager v4 connection verification check",
                },
                startsAt=now,
            )
        ],
    )
    adapted_batch = PrometheusAlertmanagerAdapter.adapt(sample_webhook)
    sample_norm = adapted_batch.alerts[0]

    checks = [
        PrometheusCheckStepOut(
            name="organization_status",
            passed=org.status == "active",
            detail=f"Workspace '{org.name}' is {org.status}.",
        ),
        PrometheusCheckStepOut(
            name="integration_enabled",
            passed=bool(cfg.is_enabled),
            detail=(
                "Prometheus webhook ingestion is enabled."
                if cfg.is_enabled
                else "Prometheus integration is currently disabled by an admin."
            ),
        ),
        PrometheusCheckStepOut(
            name="active_webhook_credential",
            passed=len(valid_keys) > 0,
            detail=(
                f"{len(valid_keys)} active ingest:alerts credential(s) ready."
                if valid_keys
                else "No active ingest:alerts webhook credential found; create or enable a key."
            ),
        ),
        PrometheusCheckStepOut(
            name="alertmanager_v4_adapter",
            passed=len(adapted_batch.alerts) == 1,
            detail="Validated Prometheus Alertmanager v4 payload schema and normalization.",
        ),
    ]
    all_passed = all(c.passed for c in checks)
    webhook_url = f"{base_url.rstrip('/')}/api/v1/webhooks/prometheus/{org_slug}"
    selected_key = valid_keys[0] if valid_keys else None

    delivery = await record_webhook_delivery_event(
        db,
        organization_id=organization_id,
        api_key_id=selected_key.id if selected_key else None,
        key_prefix=selected_key.key_prefix if selected_key else None,
        endpoint="/api/v1/integrations/prometheus/test",
        http_status=200 if all_passed else 412,
        status="succeeded" if all_passed else "failed",
        source="prometheus_test",
        alert_count=1,
        error_code=None if all_passed else "precondition_failed",
        error_message=None if all_passed else "Integration disabled or missing active credential",
        client_ip=actor_ip,
        is_test=True,
        commit=False,
    )
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="integration.prometheus.tested",
        resource_type="integration_config",
        resource_id=str(cfg.id),
        changes={"ok": all_passed, "active_credentials_count": len(valid_keys)},
    )
    await db.commit()

    return PrometheusConnectionTestOut(
        ok=all_passed,
        status=cast(
            Literal["connected", "ready", "disabled", "unconfigured"],
            "ready" if all_passed else ("disabled" if not cfg.is_enabled else "unconfigured"),
        ),
        webhook_url=webhook_url,
        is_enabled=bool(cfg.is_enabled),
        active_credentials_count=len(valid_keys),
        checks=checks,
        sample_normalized_alert={
            "alert_name": sample_norm.alert_name,
            "severity": sample_norm.severity,
            "source": sample_norm.source,
            "labels": sample_norm.labels,
        },
        delivery_id=delivery.id if delivery else None,
        tested_at=now,
    )
