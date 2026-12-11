"""PWA Web Push subscription, preferences, and VAPID key endpoints."""

import uuid

from fastapi import APIRouter, Body, Depends, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantContext, get_tenant_context
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.core.rate_limit import rate_limiter
from app.db.session import get_db
from app.models.incident import Incident
from app.models.notification import PushSubscription
from app.schemas.push import (
    PushSubscriptionCreate,
    PushSubscriptionOut,
    PushSubscriptionUpdate,
    PushTestRequest,
    VapidPublicKeyOut,
)
from app.services.notification_service import (
    deactivate_subscription,
    dispatch_push_for_incident,
    register_subscription,
    update_subscription_preferences,
)

router = APIRouter(prefix="/push", tags=["push"])


@router.get("/vapid-public-key", response_model=VapidPublicKeyOut)
async def get_vapid_public_key(
    _tenant: TenantContext = Depends(get_tenant_context),
) -> VapidPublicKeyOut:
    settings = get_settings()
    enabled = bool(settings.VAPID_PUBLIC_KEY and settings.VAPID_PRIVATE_KEY)
    return VapidPublicKeyOut(public_key=settings.VAPID_PUBLIC_KEY, enabled=enabled)


@router.get("/subscriptions", response_model=list[PushSubscriptionOut])
async def list_my_subscriptions(
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> list[PushSubscriptionOut]:
    res = await db.execute(
        select(PushSubscription)
        .where(PushSubscription.organization_id == tenant.organization_id)
        .where(PushSubscription.user_id == tenant.user.id)
        .where(PushSubscription.is_active.is_(True))
        .order_by(PushSubscription.last_seen_at.desc())
    )
    return [PushSubscriptionOut.model_validate(s) for s in res.scalars().all()]


@router.post(
    "/subscriptions",
    response_model=PushSubscriptionOut,
    status_code=status.HTTP_201_CREATED,
)
async def subscribe_push(
    payload: PushSubscriptionCreate,
    request: Request,
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> PushSubscriptionOut:
    await rate_limiter.check(f"push_sub_write:{tenant.user.id}", limit=30, window_seconds=60)
    sub = await register_subscription(
        db,
        organization_id=tenant.organization_id,
        user_id=tenant.user.id,
        payload=payload,
        user_agent=request.headers.get("User-Agent"),
    )
    return PushSubscriptionOut.model_validate(sub)


@router.patch("/subscriptions/{subscription_id}", response_model=PushSubscriptionOut)
async def update_push_preferences(
    subscription_id: uuid.UUID,
    payload: PushSubscriptionUpdate,
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> PushSubscriptionOut:
    await rate_limiter.check(f"push_sub_write:{tenant.user.id}", limit=30, window_seconds=60)
    sub = await update_subscription_preferences(
        db,
        organization_id=tenant.organization_id,
        subscription_id=subscription_id,
        user_id=tenant.user.id,
        payload=payload,
    )
    return PushSubscriptionOut.model_validate(sub)


@router.delete("/subscriptions/{subscription_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unsubscribe_push(
    subscription_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> None:
    await rate_limiter.check(f"push_sub_write:{tenant.user.id}", limit=30, window_seconds=60)
    await deactivate_subscription(
        db,
        organization_id=tenant.organization_id,
        subscription_id=subscription_id,
        user_id=tenant.user.id,
    )


@router.get("/deliveries")
async def list_my_push_deliveries(
    limit: int = Query(default=20, ge=1, le=100),
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """Return sanitized Web Push delivery logs strictly scoped to the active organization."""
    from app.schemas.push import PushDeliveryLogOut
    from app.services.notification_service import list_push_deliveries

    rows = await list_push_deliveries(
        db,
        organization_id=tenant.organization_id,
        user_id=tenant.user.id,
        is_org_admin=(tenant.role == "org_admin"),
        limit=limit,
    )
    return [PushDeliveryLogOut.model_validate(r).model_dump(mode="json") for r in rows]


@router.post("/test")
async def send_test_push(
    payload: PushTestRequest | None = Body(default=None),
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> dict[str, int]:
    await rate_limiter.check(f"push_test:{tenant.user.id}", limit=15, window_seconds=60)
    latest_inc: Incident | None = None
    if payload is not None and payload.incident_id is not None:
        latest_inc = (
            await db.execute(
                select(Incident).where(
                    Incident.id == payload.incident_id,
                    Incident.organization_id == tenant.organization_id,
                )
            )
        ).scalar_one_or_none()
        if latest_inc is None:
            raise NotFoundError("Incident not found")
    else:
        latest_inc = (
            await db.execute(
                select(Incident)
                .where(Incident.organization_id == tenant.organization_id)
                .order_by(Incident.last_alert_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    sev = payload.severity if payload else "P1"
    sent = await dispatch_push_for_incident(
        db,
        organization_id=tenant.organization_id,
        incident_id=latest_inc.id if latest_inc else None,
        title=(
            f"#{latest_inc.incident_number} {latest_inc.title}"
            if latest_inc
            else "IntelliTriage Push Diagnostic"
        ),
        body="Web Push delivery is active for this device. Tap to open triage.",
        severity=sev,
        event_type="diagnostic",
        target_user_id=tenant.user.id,
        dedup_enabled=False,
    )
    return {"sent": sent}
