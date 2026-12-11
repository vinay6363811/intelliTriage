"""Webhook ingestion endpoints for Prometheus Alertmanager and generic alert payloads."""

import json
import uuid
from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    TenantContext,
    get_client_ip,
    get_webhook_organization_id,
    get_webhook_tenant_context,
    require_tenant_roles,
    verify_webhook_request,
)
from app.core.event_bus import event_bus
from app.core.exceptions import (
    AppError,
    DatabaseUnavailableError,
    ForbiddenError,
    InvalidJsonError,
    ValidationFailedError,
)
from app.core.logging import request_id_ctx
from app.core.metrics import WEBHOOK_REQUESTS_TOTAL
from app.core.rate_limit import rate_limiter
from app.db.session import get_db, get_session_factory
from app.models.organization import LEGACY_ORG_ID
from app.schemas.webhook import (
    AlertmanagerAlertPayload,
    AlertmanagerWebhookV4,
    IngestSummaryResponse,
    SimulateAlertRequest,
)
from app.services.alert_adapters import (
    PrometheusAlertmanagerAdapter,
    adapt_webhook_payload,
)
from app.services.ingestion_service import ingest_normalized_batch
from app.services.integration_portal_service import record_webhook_delivery_event
from app.services.notification_service import dispatch_push_for_incident
from app.services.slack_service import dispatch_slack_for_incident

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])


async def _dispatch_push_background(candidates: list[dict]) -> None:
    if not candidates:
        return
    from sqlalchemy import select

    from app.models.incident import Incident
    from app.models.service import Service

    factory = get_session_factory()
    async with factory() as db:
        for item in candidates:
            inc_uuid = uuid.UUID(item["incident_id"])
            org_id = (
                uuid.UUID(item["organization_id"])
                if item.get("organization_id")
                else LEGACY_ORG_ID
            )
            await dispatch_push_for_incident(
                db,
                organization_id=org_id,
                incident_id=inc_uuid,
                title=f"#{item['incident_number']} {item['title']}",
                body=f"Incident {item['event']} ({item['severity']}) requires triage.",
                severity=item["severity"],
                event_type=str(item["event"]),
            )
            inc = (
                await db.execute(select(Incident).where(Incident.id == inc_uuid))
            ).scalar_one_or_none()
            if inc is not None:
                svc_name = None
                if inc.service_id:
                    svc_name = (
                        await db.execute(select(Service.slug).where(Service.id == inc.service_id))
                    ).scalar_one_or_none()
                slack_res = await dispatch_slack_for_incident(
                    db,
                    organization_id=inc.organization_id,
                    incident_id=inc.id,
                    incident_number=inc.incident_number,
                    title=inc.title,
                    summary=inc.summary,
                    severity=inc.severity,
                    status=inc.status,
                    affected_services=[svc_name] if svc_name else [],
                    alert_count=inc.alert_count,
                    firing_alert_count=inc.firing_alert_count,
                    event_type=str(item["event"]),
                )
                await event_bus.publish_in_tx(
                    db,
                    "slack.delivery.updated",
                    {
                        "organization_id": str(inc.organization_id),
                        "incident_id": str(inc.id),
                        "service_id": str(inc.service_id) if inc.service_id else None,
                        "severity": inc.severity,
                        "event_type": str(item["event"]),
                        "mode": slack_res.get("mode"),
                        "delivered": bool(slack_res.get("delivered")),
                    },
                )
                await db.commit()


async def handle_webhook_bytes(
    *,
    raw_body: bytes,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    db: AsyncSession,
    force_prometheus: bool = False,
) -> IngestSummaryResponse:
    """Shared ingestion pipeline for /api/v1/alerts/webhook and /api/v1/webhooks/prometheus."""
    req_id = request_id_ctx.get("-")
    ingestion_id = req_id if req_id != "-" else str(uuid.uuid4())
    header_source = request.headers.get("X-Alert-Source")
    idem_key = (
        request.headers.get("Idempotency-Key")
        or request.headers.get("X-Idempotency-Key")
    )

    logger.info(
        "webhook_received",
        ingestion_id=ingestion_id,
        body_bytes=len(raw_body),
        source_header=header_source,
        has_idempotency_key=bool(idem_key and idem_key.strip()),
    )

    ctx = get_webhook_tenant_context(request)
    client_ip = get_client_ip(request)
    organization_id = get_webhook_organization_id(request)
    api_key_id = ctx.api_key.id if ctx is not None else None
    key_prefix = ctx.api_key.key_prefix if ctx is not None else None

    if not raw_body.strip():
        WEBHOOK_REQUESTS_TOTAL.labels(status="invalid_json").inc()
        logger.warning("webhook_validation_failed", ingestion_id=ingestion_id, reason="empty_body")
        await record_webhook_delivery_event(
            db,
            organization_id=organization_id,
            api_key_id=api_key_id,
            key_prefix=key_prefix,
            endpoint=request.url.path,
            http_status=400,
            status="failed",
            error_code="invalid_json",
            error_message="Request body must not be empty",
            client_ip=client_ip,
            commit=True,
        )
        raise InvalidJsonError("Request body must not be empty")

    try:
        raw_json = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        WEBHOOK_REQUESTS_TOTAL.labels(status="invalid_json").inc()
        logger.warning(
            "webhook_validation_failed",
            ingestion_id=ingestion_id,
            reason="malformed_json",
            line=exc.lineno,
            column=exc.colno,
        )
        await record_webhook_delivery_event(
            db,
            organization_id=organization_id,
            api_key_id=api_key_id,
            key_prefix=key_prefix,
            endpoint=request.url.path,
            http_status=400,
            status="failed",
            error_code="invalid_json",
            error_message=f"Malformed JSON payload at line {exc.lineno}, column {exc.colno}",
            client_ip=client_ip,
            commit=True,
        )
        raise InvalidJsonError(
            "Malformed JSON payload",
            details={"line": exc.lineno, "column": exc.colno},
        ) from exc

    try:
        if force_prometheus:
            am_payload = AlertmanagerWebhookV4.model_validate(raw_json)
            batch = PrometheusAlertmanagerAdapter.adapt(am_payload, source_override=header_source)
        else:
            batch = adapt_webhook_payload(raw_json, header_source=header_source)
    except ValidationError as exc:
        WEBHOOK_REQUESTS_TOTAL.labels(status="validation_error").inc()
        logger.warning(
            "webhook_validation_failed",
            ingestion_id=ingestion_id,
            reason="schema_validation_error",
            error_count=len(exc.errors()),
        )
        await record_webhook_delivery_event(
            db,
            organization_id=organization_id,
            api_key_id=api_key_id,
            key_prefix=key_prefix,
            endpoint=request.url.path,
            http_status=422,
            status="failed",
            error_code="validation_error",
            error_message=f"Alert payload validation failed ({len(exc.errors())} field errors)",
            client_ip=client_ip,
            commit=True,
        )
        raise ValidationFailedError(
            "Alert payload validation failed",
            details=exc.errors(include_url=False),
        ) from exc

    logger.info(
        "webhook_payload_validated",
        ingestion_id=ingestion_id,
        source=batch.source,
        alert_count=len(batch.alerts),
    )
    logger.info(
        "webhook_alerts_normalized",
        ingestion_id=ingestion_id,
        source=batch.source,
        normalized_count=len(batch.alerts),
    )

    try:
        summary, push_candidates, http_status = await ingest_normalized_batch(
            db,
            batch,
            organization_id=organization_id,
            idempotency_key=idem_key.strip()[:255] if idem_key and idem_key.strip() else None,
        )
    except DatabaseUnavailableError:
        logger.error(
            "webhook_ingestion_unavailable",
            ingestion_id=ingestion_id,
            organization_id=str(organization_id),
            source=batch.source,
        )
        raise
    except AppError as exc:
        logger.warning(
            "webhook_ingestion_rejected",
            ingestion_id=ingestion_id,
            organization_id=str(organization_id),
            code=exc.code,
            status_code=exc.status_code,
        )
        await record_webhook_delivery_event(
            db,
            organization_id=organization_id,
            api_key_id=api_key_id,
            key_prefix=key_prefix,
            endpoint=request.url.path,
            http_status=exc.status_code,
            status="rejected",
            source=batch.source,
            alert_count=len(batch.alerts),
            error_code=exc.code,
            error_message=exc.message,
            client_ip=client_ip,
            commit=True,
        )
        raise

    summary.success = True
    if summary.accepted_count == 0:
        summary.accepted_count = summary.received
    if summary.persisted_count == 0:
        summary.persisted_count = (
            summary.created_incidents
            + summary.attached_alerts
            + summary.deduplicated_alerts
            + summary.resolved_alerts
            + summary.suppressed_alerts
        )
    summary.ingestion_id = ingestion_id
    response.status_code = http_status
    is_replay = bool(summary.idempotent_replay)
    await record_webhook_delivery_event(
        db,
        organization_id=organization_id,
        api_key_id=api_key_id,
        key_prefix=key_prefix,
        endpoint=request.url.path,
        http_status=http_status,
        status="succeeded",
        source=batch.source,
        alert_count=summary.received,
        created_incidents=0 if is_replay else summary.created_incidents,
        deduplicated_alerts=0 if is_replay else summary.deduplicated_alerts,
        error_code="idempotent_replay" if is_replay else None,
        client_ip=client_ip,
        idempotent_replay=is_replay,
        commit=True,
    )
    if push_candidates:
        background_tasks.add_task(_dispatch_push_background, push_candidates)
    return summary


@router.post(
    "/prometheus",
    response_model=IngestSummaryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def receive_prometheus_webhook(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    raw_body: bytes = Depends(verify_webhook_request),
    db: AsyncSession = Depends(get_db),
) -> IngestSummaryResponse:
    """Ingest Prometheus Alertmanager Webhook v4 payloads."""
    return await handle_webhook_bytes(
        raw_body=raw_body,
        request=request,
        response=response,
        background_tasks=background_tasks,
        db=db,
        force_prometheus=True,
    )


@router.post(
    "/prometheus/{org_slug}",
    response_model=IngestSummaryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def receive_org_prometheus_webhook(
    org_slug: str,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    raw_body: bytes = Depends(verify_webhook_request),
    db: AsyncSession = Depends(get_db),
) -> IngestSummaryResponse:
    """Organization-specific Alertmanager v4 endpoint verifying API key ownership."""
    ctx = get_webhook_tenant_context(request)
    clean_slug = org_slug.strip().lower()
    if (
        ctx is not None
        and ctx.organization_slug is not None
        and ctx.organization_slug != clean_slug
    ):
        await record_webhook_delivery_event(
            db,
            organization_id=ctx.organization_id,
            api_key_id=ctx.api_key.id,
            key_prefix=ctx.api_key.key_prefix,
            endpoint=request.url.path,
            http_status=403,
            status="rejected",
            error_code="cross_tenant_credential_mismatch",
            error_message="Webhook credential does not belong to target organization",
            client_ip=get_client_ip(request),
            commit=True,
        )
        raise ForbiddenError("Webhook credential does not belong to target organization")
    return await handle_webhook_bytes(
        raw_body=raw_body,
        request=request,
        response=response,
        background_tasks=background_tasks,
        db=db,
        force_prometheus=True,
    )


@router.post("/simulate", response_model=IngestSummaryResponse)
async def simulate_prometheus_alert(
    payload: SimulateAlertRequest,
    response: Response,
    background_tasks: BackgroundTasks,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> IngestSummaryResponse:
    """Inject synthetic Prometheus Alertmanager v4 batches for verification."""
    await rate_limiter.check(f"webhook_sim:{tenant.user.id}", limit=60, window_seconds=60)
    now = datetime.now(UTC)
    labels = {
        "alertname": payload.alert_name,
        "severity": payload.severity,
        "service": payload.service,
        "env": payload.env,
        "cluster": payload.cluster,
        "instance": payload.instance,
        **payload.extra_labels,
    }
    annotations = {
        "summary": payload.summary,
        "description": payload.description,
    }
    if payload.runbook_url:
        annotations["runbook_url"] = payload.runbook_url

    alerts = [
        AlertmanagerAlertPayload(
            status=payload.status,
            labels=labels,
            annotations=annotations,
            startsAt=now,
            endsAt=now if payload.status == "resolved" else None,
        )
        for _ in range(payload.repeat_count)
    ]
    webhook = AlertmanagerWebhookV4(
        status=payload.status,
        groupLabels={"service": payload.service, "env": payload.env},
        commonLabels={"env": payload.env, "cluster": payload.cluster},
        alerts=alerts,
    )
    batch = PrometheusAlertmanagerAdapter.adapt(webhook)
    summary, push_candidates, http_status = await ingest_normalized_batch(
        db,
        batch,
        organization_id=tenant.organization_id,
    )
    response.status_code = http_status
    if push_candidates:
        background_tasks.add_task(_dispatch_push_background, push_candidates)
    return summary
