"""VAPID Web Push subscription management and async background push delivery."""

import asyncio
import json
import uuid
from datetime import UTC, datetime
from typing import Any

import structlog
from pywebpush import WebPushException, webpush
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.core.metrics import WEBPUSH_DELIVERIES_TOTAL
from app.db.session import get_session_factory
from app.models.incident import Incident
from app.models.notification import NotificationLog, PushSubscription
from app.models.organization import LEGACY_ORG_ID, Organization, OrganizationMembership
from app.models.user import User
from app.schemas.push import PushSubscriptionCreate, PushSubscriptionUpdate
from app.services.deduplication_service import severity_rank

logger = structlog.get_logger(__name__)


def _send_single_webpush(
    subscription_info: dict[str, Any],
    payload_json: str,
    vapid_private_key: str,
    vapid_subject: str,
) -> int:
    """Blocking pywebpush call executed off the event loop via asyncio.to_thread."""
    response = webpush(
        subscription_info=subscription_info,
        data=payload_json,
        vapid_private_key=vapid_private_key,
        vapid_claims={"sub": vapid_subject},
        ttl=300,
    )
    return getattr(response, "status_code", 201)


async def list_push_deliveries(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
    is_org_admin: bool,
    limit: int = 20,
) -> list[NotificationLog]:
    """Return sanitized Web Push delivery history scoped strictly to one organization."""
    stmt = (
        select(NotificationLog)
        .where(NotificationLog.organization_id == organization_id)
        .where(NotificationLog.channel == "webpush")
    )
    if not is_org_admin:
        stmt = stmt.where(NotificationLog.user_id == user_id)
    stmt = stmt.order_by(NotificationLog.sent_at.desc()).limit(limit)
    return list((await db.execute(stmt)).scalars().all())


def build_webpush_payload(
    *,
    incident_id: uuid.UUID | None,
    title: str,
    body: str,
    severity: str,
) -> dict[str, Any]:
    """Construct standardized Web Push notification payload linking to incident triage."""
    target_url = f"/incidents/{incident_id}" if incident_id else "/incidents"
    tag = f"incident-{incident_id}" if incident_id else "intellitriage-diagnostic"
    return {
        "title": f"[{severity}] {title}",
        "body": body,
        "incident_id": str(incident_id) if incident_id else None,
        "severity": severity,
        "url": target_url,
        "tag": tag,
    }


async def register_subscription(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    user_id: uuid.UUID,
    payload: PushSubscriptionCreate,
    user_agent: str | None,
) -> PushSubscription:
    """Upsert browser or Android PWA Web Push subscription for current user."""
    res = await db.execute(
        select(PushSubscription).where(
            PushSubscription.organization_id == organization_id,
            PushSubscription.endpoint == payload.endpoint,
        )
    )
    existing = res.scalar_one_or_none()
    now = datetime.now(UTC)
    if existing is not None:
        existing.user_id = user_id
        existing.p256dh = payload.keys.p256dh
        existing.auth = payload.keys.auth
        existing.platform = payload.platform
        existing.user_agent = user_agent
        existing.min_severity = payload.min_severity
        existing.notify_on_resolved = payload.notify_on_resolved
        existing.is_active = True
        existing.last_seen_at = now
        await db.commit()
        await db.refresh(existing)
        return existing

    sub = PushSubscription(
        organization_id=organization_id,
        user_id=user_id,
        endpoint=payload.endpoint,
        p256dh=payload.keys.p256dh,
        auth=payload.keys.auth,
        platform=payload.platform,
        user_agent=user_agent,
        min_severity=payload.min_severity,
        notify_on_resolved=payload.notify_on_resolved,
        is_active=True,
        last_seen_at=now,
    )
    db.add(sub)
    await db.commit()
    await db.refresh(sub)
    return sub


async def update_subscription_preferences(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    subscription_id: uuid.UUID,
    user_id: uuid.UUID,
    payload: PushSubscriptionUpdate,
) -> PushSubscription:
    """Update severity threshold and resolution preferences for a user's push subscription."""
    res = await db.execute(
        select(PushSubscription)
        .where(PushSubscription.organization_id == organization_id)
        .where(PushSubscription.id == subscription_id)
        .where(PushSubscription.user_id == user_id)
    )
    sub = res.scalar_one_or_none()
    if sub is None:
        raise NotFoundError("Push subscription not found")

    if payload.min_severity is not None:
        sub.min_severity = payload.min_severity
    if payload.notify_on_resolved is not None:
        sub.notify_on_resolved = payload.notify_on_resolved
    sub.last_seen_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(sub)
    return sub


async def deactivate_subscription(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    subscription_id: uuid.UUID,
    user_id: uuid.UUID,
) -> None:
    res = await db.execute(
        select(PushSubscription)
        .where(PushSubscription.organization_id == organization_id)
        .where(PushSubscription.id == subscription_id)
        .where(PushSubscription.user_id == user_id)
    )
    sub = res.scalar_one_or_none()
    if sub is None:
        raise NotFoundError("Push subscription not found")
    sub.is_active = False
    await db.commit()


async def dispatch_push_for_incident(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
    incident_id: uuid.UUID | None,
    title: str,
    body: str,
    severity: str,
    event_type: str = "created",
    target_user_id: uuid.UUID | None = None,
    target_user_ids: list[uuid.UUID] | None = None,
    dedup_context: str | None = None,
    dedup_enabled: bool = True,
) -> int:
    """Send VAPID Web Push alerts honoring per-device preferences & duplicate suppression."""
    settings = get_settings()
    if not settings.VAPID_PUBLIC_KEY or not settings.VAPID_PRIVATE_KEY:
        return 0
    if target_user_ids is not None and len(target_user_ids) == 0:
        return 0

    stmt = (
        select(PushSubscription)
        .join(User, User.id == PushSubscription.user_id)
        .join(Organization, Organization.id == PushSubscription.organization_id)
        .outerjoin(
            OrganizationMembership,
            (OrganizationMembership.user_id == PushSubscription.user_id)
            & (OrganizationMembership.organization_id == PushSubscription.organization_id),
        )
        .where(PushSubscription.organization_id == organization_id)
        .where(PushSubscription.is_active.is_(True))
        .where(User.is_active.is_(True))
        .where(Organization.status == "active")
        .where(func.coalesce(Organization.settings["webpush_enabled"].astext, "true") != "false")
        .where(
            OrganizationMembership.is_active.is_(True)
            | (
                OrganizationMembership.id.is_(None)
                & (PushSubscription.organization_id == LEGACY_ORG_ID)
                & (User.default_organization_id == LEGACY_ORG_ID)
            )
        )
    )
    if target_user_id is not None:
        stmt = stmt.where(PushSubscription.user_id == target_user_id)
    if target_user_ids is not None:
        stmt = stmt.where(PushSubscription.user_id.in_(target_user_ids))

    subs = list((await db.execute(stmt)).scalars().all())
    if not subs:
        return 0

    payload_json = json.dumps(
        build_webpush_payload(
            incident_id=incident_id,
            title=title,
            body=body,
            severity=severity,
        )
    )

    sent_count = 0
    seen_user_dedup: set[str] = set()

    for sub in subs:
        min_sev = getattr(sub, "min_severity", "P2") or "P2"
        notify_resolved = bool(getattr(sub, "notify_on_resolved", False))

        if event_type == "resolved" and not notify_resolved:
            continue
        if severity_rank(severity) < severity_rank(min_sev):
            continue

        dedup_tag: str | None = None
        if dedup_enabled and incident_id is not None:
            suffix = f":{dedup_context}" if dedup_context else ""
            dedup_tag = f"webpush:{incident_id}:{sub.id}:{event_type}{suffix}:{severity}"
            if dedup_tag in seen_user_dedup:
                continue
            already_sent = (
                await db.execute(
                    select(NotificationLog.id)
                    .where(NotificationLog.organization_id == organization_id)
                    .where(NotificationLog.channel == "webpush")
                    .where(NotificationLog.status == "sent")
                    .where(NotificationLog.dedup_tag == dedup_tag)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if already_sent is not None:
                continue

        sub_info = {
            "endpoint": sub.endpoint,
            "keys": {"p256dh": sub.p256dh, "auth": sub.auth},
        }
        try:
            await asyncio.to_thread(
                _send_single_webpush,
                sub_info,
                payload_json,
                settings.VAPID_PRIVATE_KEY,
                settings.VAPID_SUBJECT,
            )
            sent_count += 1
            if dedup_tag:
                seen_user_dedup.add(dedup_tag)
            WEBPUSH_DELIVERIES_TOTAL.labels(status="sent").inc()
            db.add(
                NotificationLog(
                    organization_id=organization_id,
                    incident_id=incident_id,
                    user_id=sub.user_id,
                    channel="webpush",
                    status="sent",
                    dedup_tag=dedup_tag,
                    attempt_count=1,
                )
            )
        except WebPushException as exc:
            status_code = getattr(exc.response, "status_code", None)
            deactivated = status_code in {404, 410}
            if deactivated:
                sub.is_active = False
            WEBPUSH_DELIVERIES_TOTAL.labels(status="failed").inc()
            safe_error = (
                f"WebPush HTTP {status_code}"
                if status_code is not None
                else f"WebPush {type(exc).__name__}"
            )
            db.add(
                NotificationLog(
                    organization_id=organization_id,
                    incident_id=incident_id,
                    user_id=sub.user_id,
                    channel="webpush",
                    status="failed",
                    dedup_tag=dedup_tag,
                    attempt_count=1,
                    error_message=safe_error[:500],
                )
            )
            logger.warning(
                "webpush_delivery_failed",
                status_code=status_code,
                deactivated=deactivated,
                error_type=type(exc).__name__,
            )
        except Exception as exc:
            WEBPUSH_DELIVERIES_TOTAL.labels(status="failed").inc()
            logger.warning("webpush_unexpected_error", error_type=type(exc).__name__)

    await db.commit()
    return sent_count


async def dispatch_push_for_incident_background(
    incident_id: uuid.UUID,
    event_type: str,
    *,
    target_user_ids: list[uuid.UUID] | None = None,
    dedup_context: str | None = None,
    extra_note: str | None = None,
) -> None:
    """Load incident summary safely and dispatch Web Push alerts in a background task."""
    try:
        factory = get_session_factory()
        async with factory() as db:
            inc = (
                await db.execute(select(Incident).where(Incident.id == incident_id))
            ).scalar_one_or_none()
            if inc is None:
                return

            if event_type == "resolved":
                body = f"Incident resolved ({inc.severity}). Tap to review recovery timeline."
            elif event_type == "escalated":
                note_part = f" ({extra_note})" if extra_note else ""
                body = (
                    f"Incident escalated{note_part} at {inc.severity}. "
                    "Immediate triage recommended."
                )
            else:
                body = f"Incident {event_type} ({inc.severity}) requires triage."

            await dispatch_push_for_incident(
                db,
                organization_id=inc.organization_id,
                incident_id=inc.id,
                title=f"#{inc.incident_number} {inc.title}",
                body=body,
                severity=inc.severity,
                event_type=event_type,
                target_user_ids=target_user_ids,
                dedup_context=dedup_context,
            )
    except Exception as exc:
        logger.warning(
            "webpush_background_task_error",
            incident_id=str(incident_id),
            event_type=event_type,
            error_type=type(exc).__name__,
        )
