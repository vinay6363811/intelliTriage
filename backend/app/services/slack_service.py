"""Slack Block Kit notification builder, SSRF-safe webhook dispatcher, and retry/dedup engine."""

import asyncio
import uuid
from typing import Any

import httpx
import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.event_bus import event_bus
from app.core.security import decrypt_secret, encrypt_secret
from app.db.session import get_session_factory
from app.models.incident import Incident
from app.models.notification import IntegrationConfig, NotificationLog
from app.models.organization import LEGACY_ORG_ID
from app.models.service import Service
from app.services.deduplication_service import severity_rank
from app.utils.urls import mask_webhook_url, validate_outbound_webhook_url

logger = structlog.get_logger(__name__)

_MAX_SLACK_ATTEMPTS = 3
_RETRY_BACKOFF_SECONDS = (0.25, 0.5)

DEFAULT_SLACK_EVENT_PREFS: dict[str, bool] = {
    "created": True,
    "escalated": True,
    "acknowledged": True,
    "resolved": True,
}

_SEVERITY_EMOJI = {
    "P1": ":rotating_light:",
    "P2": ":warning:",
    "P3": ":large_yellow_circle:",
    "P4": ":information_source:",
}


def normalize_slack_event_preferences(raw: Any) -> dict[str, bool]:
    """Normalize per-event Slack notification toggles with safe defaults."""
    merged = dict(DEFAULT_SLACK_EVENT_PREFS)
    if isinstance(raw, dict):
        for key in DEFAULT_SLACK_EVENT_PREFS:
            if key in raw:
                merged[key] = bool(raw[key])
    return merged


def _is_retryable_status(status_code: int) -> bool:
    return status_code == 429 or 500 <= status_code < 600


def _parse_retry_after(header_val: str | None, fallback: float) -> float:
    if not header_val:
        return fallback
    try:
        parsed = float(header_val.strip())
        return max(0.05, min(2.0, parsed))
    except ValueError:
        return fallback


def build_slack_incident_payload(
    *,
    incident_id: uuid.UUID,
    incident_number: int,
    title: str,
    summary: str | None,
    severity: str,
    status: str,
    affected_services: list[str],
    alert_count: int,
    firing_alert_count: int,
    event_type: str,
    channel: str | None = None,
) -> dict[str, Any]:
    """Construct Slack Block Kit payload containing full incident triage context."""
    settings = get_settings()
    base_url = settings.DASHBOARD_BASE_URL.rstrip("/")
    dashboard_link = f"{base_url}/incidents/{incident_id}"
    services_text = ", ".join(sorted(set(affected_services))) if affected_services else "unassigned"
    emoji = _SEVERITY_EMOJI.get(severity, ":bell:")
    header_text = f"{emoji} [{severity}] Incident #{incident_number} ({event_type.upper()})"

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": header_text[:150], "emoji": True},
        },
        {
            "type": "section",
            "fields": [
                {
                    "type": "mrkdwn",
                    "text": f"*Incident ID:*\n#{incident_number} (`{str(incident_id)[:8]}`)",
                },
                {"type": "mrkdwn", "text": f"*Severity / Status:*\n`{severity}` / `{status}`"},
                {"type": "mrkdwn", "text": f"*Affected Services:*\n{services_text}"},
                {
                    "type": "mrkdwn",
                    "text": f"*Alert Count:*\n{firing_alert_count} firing / {alert_count} total",
                },
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*Incident Details:*\n*{title}*\n"
                    f"{summary or 'Inspect correlated telemetry in IntelliTriage.'}"
                ),
            },
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Open Incident in IntelliTriage"},
                    "url": dashboard_link,
                    "style": "danger" if severity == "P1" else "primary",
                }
            ],
        },
    ]

    payload: dict[str, Any] = {
        "text": f"[{severity}] Incident #{incident_number}: {title} ({dashboard_link})",
        "blocks": blocks,
        "metadata": {
            "incident_id": str(incident_id),
            "incident_number": incident_number,
            "severity": severity,
            "event_type": event_type,
            "affected_services": affected_services,
            "alert_count": alert_count,
            "dashboard_link": dashboard_link,
        },
    }
    if channel:
        payload["channel"] = channel
    return payload


async def resolve_slack_runtime_config(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> dict[str, Any]:
    """Resolve Slack webhook URL & preferences from DB integration_configs or env."""
    settings = get_settings()
    row = (
        await db.execute(
            select(IntegrationConfig).where(
                IntegrationConfig.organization_id == organization_id,
                IntegrationConfig.provider == "slack",
            )
        )
    ).scalar_one_or_none()

    row_extra = getattr(row, "extra_config", None) if row is not None else None
    event_prefs = normalize_slack_event_preferences(
        row_extra.get("events") if isinstance(row_extra, dict) else None
    )

    if row is not None and row.webhook_url_encrypted:
        decrypted = decrypt_secret(row.webhook_url_encrypted)
        if decrypted:
            return {
                "configured": True,
                "source": "database",
                "is_enabled": row.is_enabled,
                "webhook_url": decrypted,
                "masked_webhook_url": mask_webhook_url(decrypted),
                "channel_name": row.channel_name or settings.SLACK_DEFAULT_CHANNEL,
                "min_severity": row.min_severity or settings.SLACK_NOTIFY_MIN_SEVERITY,
                "event_preferences": event_prefs,
            }

    if organization_id == LEGACY_ORG_ID and settings.SLACK_WEBHOOK_URL.strip():
        env_url = settings.SLACK_WEBHOOK_URL.strip()
        return {
            "configured": True,
            "source": "environment",
            "is_enabled": True,
            "webhook_url": env_url,
            "masked_webhook_url": mask_webhook_url(env_url),
            "channel_name": settings.SLACK_DEFAULT_CHANNEL,
            "min_severity": settings.SLACK_NOTIFY_MIN_SEVERITY,
            "event_preferences": event_prefs,
        }

    default_channel = (
        row.channel_name if row and row.channel_name else settings.SLACK_DEFAULT_CHANNEL
    )
    default_sev = (
        row.min_severity if row and row.min_severity else settings.SLACK_NOTIFY_MIN_SEVERITY
    )
    return {
        "configured": False,
        "source": "none",
        "is_enabled": False,
        "webhook_url": "",
        "masked_webhook_url": None,
        "channel_name": default_channel,
        "min_severity": default_sev,
        "event_preferences": event_prefs,
    }


async def upsert_slack_config(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    webhook_url: str | None,
    channel_name: str,
    min_severity: str,
    is_enabled: bool,
    event_preferences: dict[str, bool] | None = None,
) -> IntegrationConfig:
    """Persist Fernet-encrypted Slack webhook credentials and preferences in PostgreSQL."""
    row = (
        await db.execute(
            select(IntegrationConfig).where(
                IntegrationConfig.organization_id == organization_id,
                IntegrationConfig.provider == "slack",
            )
        )
    ).scalar_one_or_none()

    encrypted = encrypt_secret(webhook_url.strip()) if webhook_url and webhook_url.strip() else None
    if row is None:
        normalized_events = normalize_slack_event_preferences(event_preferences)
        row = IntegrationConfig(
            organization_id=organization_id,
            provider="slack",
            is_enabled=is_enabled,
            webhook_url_encrypted=encrypted,
            channel_name=channel_name.strip() or "#incidents",
            min_severity=min_severity,
            extra_config={"events": normalized_events},
        )
        db.add(row)
    else:
        existing_extra = dict(row.extra_config) if isinstance(row.extra_config, dict) else {}
        if event_preferences is not None:
            existing_extra["events"] = normalize_slack_event_preferences(event_preferences)
        elif "events" not in existing_extra:
            existing_extra["events"] = dict(DEFAULT_SLACK_EVENT_PREFS)
        row.extra_config = existing_extra
        row.is_enabled = is_enabled
        if encrypted is not None:
            row.webhook_url_encrypted = encrypted
        row.channel_name = channel_name.strip() or "#incidents"
        row.min_severity = min_severity

    await db.commit()
    await db.refresh(row)
    return row


async def dispatch_slack_for_incident(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    incident_id: uuid.UUID,
    incident_number: int,
    title: str,
    summary: str | None,
    severity: str,
    status: str,
    affected_services: list[str],
    alert_count: int,
    firing_alert_count: int,
    event_type: str,
    force_simulate: bool = False,
    allow_duplicate: bool = False,
    dedup_context: str | None = None,
) -> dict[str, Any]:
    """Send, retry cleanly, or simulate a deduplicated SSRF-checked Slack notification."""
    settings = get_settings()
    cfg = await resolve_slack_runtime_config(db, organization_id=organization_id)
    suffix = f":{dedup_context}" if dedup_context else ""
    dedup_tag = f"slack:{incident_id}:{event_type}{suffix}:{severity}"

    if not force_simulate and not allow_duplicate:
        already_sent = (
            await db.execute(
                select(NotificationLog.id)
                .where(NotificationLog.organization_id == organization_id)
                .where(NotificationLog.channel == "slack")
                .where(NotificationLog.dedup_tag == dedup_tag)
                .where(NotificationLog.status == "sent")
                .limit(1)
            )
        ).scalar_one_or_none()
        if already_sent is not None:
            return {
                "delivered": False,
                "mode": "deduplicated",
                "reason": f"Notification already delivered for {dedup_tag}",
                "attempts": 0,
                "payload": None,
            }

    event_prefs = cfg.get("event_preferences", DEFAULT_SLACK_EVENT_PREFS)
    if (
        not force_simulate
        and event_type in DEFAULT_SLACK_EVENT_PREFS
        and not event_prefs.get(event_type, True)
    ):
        return {
            "delivered": False,
            "mode": "skipped_preference",
            "reason": f"Slack notifications disabled for '{event_type}' events",
            "attempts": 0,
            "payload": None,
        }

    if (
        not force_simulate
        and severity_rank(severity) < severity_rank(str(cfg["min_severity"]))
    ):
        return {
            "delivered": False,
            "mode": "skipped_severity",
            "reason": f"Incident severity {severity} below Slack threshold {cfg['min_severity']}",
            "attempts": 0,
            "payload": None,
        }

    payload = build_slack_incident_payload(
        incident_id=incident_id,
        incident_number=incident_number,
        title=title,
        summary=summary,
        severity=severity,
        status=status,
        affected_services=affected_services,
        alert_count=alert_count,
        firing_alert_count=firing_alert_count,
        event_type=event_type,
        channel=str(cfg["channel_name"]),
    )

    if force_simulate or not cfg["configured"] or not cfg["is_enabled"]:
        reason = (
            "Simulated via Slack Notification Simulator"
            if force_simulate
            else "Slack webhook credentials missing or disabled"
        )
        db.add(
            NotificationLog(
                organization_id=organization_id,
                incident_id=incident_id if not force_simulate else None,
                channel="slack",
                status="simulated",
                dedup_tag=dedup_tag,
                attempt_count=1,
                error_message=reason,
            )
        )
        await db.commit()
        return {
            "delivered": False,
            "mode": "simulated",
            "reason": reason,
            "attempts": 1,
            "payload": payload,
        }

    safe_url = validate_outbound_webhook_url(
        str(cfg["webhook_url"]),
        allowed_hosts=settings.SLACK_ALLOWED_HOSTS,
    )
    if not safe_url:
        err_msg = "Blocked unsafe or unapproved Slack webhook destination URL"
        db.add(
            NotificationLog(
                organization_id=organization_id,
                incident_id=incident_id,
                channel="slack",
                status="failed",
                dedup_tag=dedup_tag,
                attempt_count=1,
                error_message=err_msg,
            )
        )
        await db.commit()
        logger.warning(
            "slack_destination_blocked",
            incident_id=str(incident_id),
            event_type=event_type,
        )
        return {
            "delivered": False,
            "mode": "failed",
            "reason": err_msg,
            "attempts": 1,
            "payload": payload,
        }

    last_status: int | None = None
    last_err_msg = "Slack delivery failed"
    last_exc_type: str | None = None
    attempts_used = 0

    for attempt in range(1, _MAX_SLACK_ATTEMPTS + 1):
        attempts_used = attempt
        try:
            async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
                resp = await client.post(safe_url, json=payload)
            last_status = resp.status_code

            if 200 <= resp.status_code < 300:
                db.add(
                    NotificationLog(
                        organization_id=organization_id,
                        incident_id=incident_id,
                        channel="slack",
                        status="sent",
                        dedup_tag=dedup_tag,
                        attempt_count=attempt,
                    )
                )
                await db.commit()
                logger.info(
                    "slack_delivery_succeeded",
                    incident_id=str(incident_id),
                    event_type=event_type,
                    severity=severity,
                    attempts=attempt,
                    status_code=resp.status_code,
                )
                return {
                    "delivered": True,
                    "mode": "live",
                    "status_code": resp.status_code,
                    "attempts": attempt,
                    "payload": payload,
                }

            # Sanitize HTTP error body/metadata; never include target URL or token
            last_err_msg = f"Slack HTTP {resp.status_code}: {resp.text[:160]}"
            if _is_retryable_status(resp.status_code) and attempt < _MAX_SLACK_ATTEMPTS:
                delay = _RETRY_BACKOFF_SECONDS[attempt - 1]
                if resp.status_code == 429:
                    delay = _parse_retry_after(resp.headers.get("Retry-After"), delay)
                await asyncio.sleep(delay)
                continue
            break
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc_type = type(exc).__name__
            last_err_msg = f"Slack network error: {last_exc_type}"
            if attempt < _MAX_SLACK_ATTEMPTS:
                await asyncio.sleep(_RETRY_BACKOFF_SECONDS[attempt - 1])
                continue
            break
        except Exception as exc:
            last_exc_type = type(exc).__name__
            last_err_msg = f"Slack delivery error: {last_exc_type}"
            break

    db.add(
        NotificationLog(
            organization_id=organization_id,
            incident_id=incident_id,
            channel="slack",
            status="failed",
            dedup_tag=dedup_tag,
            attempt_count=attempts_used,
            error_message=last_err_msg,
        )
    )
    await db.commit()
    logger.warning(
        "slack_delivery_failed",
        incident_id=str(incident_id),
        event_type=event_type,
        severity=severity,
        attempts=attempts_used,
        status_code=last_status,
        error_type=last_exc_type,
    )
    result: dict[str, Any] = {
        "delivered": False,
        "mode": "failed",
        "reason": last_err_msg,
        "attempts": attempts_used,
        "payload": payload,
    }
    if last_status is not None:
        result["status_code"] = last_status
    return result


async def dispatch_slack_for_incident_background(
    incident_id: uuid.UUID,
    event_type: str,
    *,
    dedup_context: str | None = None,
) -> None:
    """Safely load incident context and dispatch Slack notifications in a background task."""
    try:
        factory = get_session_factory()
        async with factory() as db:
            inc = (
                await db.execute(select(Incident).where(Incident.id == incident_id))
            ).scalar_one_or_none()
            if inc is None:
                return
            svc_slug: str | None = None
            if inc.service_id is not None:
                svc_slug = (
                    await db.execute(select(Service.slug).where(Service.id == inc.service_id))
                ).scalar_one_or_none()

            result = await dispatch_slack_for_incident(
                db,
                organization_id=inc.organization_id,
                incident_id=inc.id,
                incident_number=inc.incident_number,
                title=inc.title,
                summary=inc.summary,
                severity=inc.severity,
                status=inc.status,
                affected_services=[svc_slug] if svc_slug else [],
                alert_count=inc.alert_count,
                firing_alert_count=inc.firing_alert_count,
                event_type=event_type,
                dedup_context=dedup_context,
            )
            await event_bus.publish_in_tx(
                db,
                "slack.delivery.updated",
                {
                    "organization_id": str(inc.organization_id),
                    "incident_id": str(inc.id),
                    "service_id": str(inc.service_id) if inc.service_id else None,
                    "severity": inc.severity,
                    "event_type": event_type,
                    "mode": result.get("mode"),
                    "delivered": bool(result.get("delivered")),
                },
            )
            await db.commit()
    except Exception as exc:
        logger.warning(
            "slack_background_task_error",
            incident_id=str(incident_id),
            event_type=event_type,
            error_type=type(exc).__name__,
        )


async def get_slack_metrics(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> dict[str, Any]:
    """Return Slack delivery counts and latest timestamp."""
    total_sent = int(
        (
            await db.execute(
                select(func.count(NotificationLog.id))
                .where(NotificationLog.organization_id == organization_id)
                .where(NotificationLog.channel == "slack")
                .where(NotificationLog.status == "sent")
            )
        ).scalar_one()
    )
    last_sent_at = (
        await db.execute(
            select(NotificationLog.sent_at)
            .where(NotificationLog.organization_id == organization_id)
            .where(NotificationLog.channel == "slack")
            .where(NotificationLog.status == "sent")
            .order_by(NotificationLog.sent_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return {
        "total_sent": total_sent,
        "last_sent_at": last_sent_at.isoformat() if last_sent_at else None,
    }


async def list_recent_slack_deliveries(
    db: AsyncSession,
    limit: int = 15,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> dict[str, Any]:
    """Return sanitized recent Slack delivery logs and failure totals."""
    total_failed = int(
        (
            await db.execute(
                select(func.count(NotificationLog.id))
                .where(NotificationLog.organization_id == organization_id)
                .where(NotificationLog.channel == "slack")
                .where(NotificationLog.status == "failed")
            )
        ).scalar_one()
    )
    rows = (
        await db.execute(
            select(NotificationLog)
            .where(NotificationLog.organization_id == organization_id)
            .where(NotificationLog.channel == "slack")
            .order_by(NotificationLog.sent_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    items = [
        {
            "id": str(r.id),
            "incident_id": str(r.incident_id) if r.incident_id else None,
            "status": r.status,
            "dedup_tag": r.dedup_tag,
            "attempt_count": r.attempt_count,
            "error_message": r.error_message,
            "sent_at": r.sent_at.isoformat(),
        }
        for r in rows
    ]
    return {
        "total_failed": total_failed,
        "items": items,
    }
