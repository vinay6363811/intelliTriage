"""PWA Web Push subscription, preferences, and VAPID key endpoints."""

import uuid

from fastapi import APIRouter, Body, Depends, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.rate_limit import rate_limiter
from app.db.session import get_db
from app.models.incident import Incident
from app.models.notification import PushSubscription
from app.models.user import User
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
    _user: User = Depends(get_current_user),
) -> VapidPublicKeyOut:
    settings = get_settings()
    enabled = bool(settings.VAPID_PUBLIC_KEY and settings.VAPID_PRIVATE_KEY)
    return VapidPublicKeyOut(public_key=settings.VAPID_PUBLIC_KEY, enabled=enabled)


@router.get("/subscriptions", response_model=list[PushSubscriptionOut])
async def list_my_subscriptions(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[PushSubscriptionOut]:
    res = await db.execute(
        select(PushSubscription)
        .where(PushSubscription.user_id == user.id)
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
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PushSubscriptionOut:
    await rate_limiter.check(f"push_sub_write:{user.id}", limit=30, window_seconds=60)
    sub = await register_subscription(
        db,
        user_id=user.id,
        payload=payload,
        user_agent=request.headers.get("User-Agent"),
    )
    return PushSubscriptionOut.model_validate(sub)


@router.patch("/subscriptions/{subscription_id}", response_model=PushSubscriptionOut)
async def update_push_preferences(
    subscription_id: uuid.UUID,
    payload: PushSubscriptionUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PushSubscriptionOut:
    await rate_limiter.check(f"push_sub_write:{user.id}", limit=30, window_seconds=60)
    sub = await update_subscription_preferences(
        db,
        subscription_id=subscription_id,
        user_id=user.id,
        payload=payload,
    )
    return PushSubscriptionOut.model_validate(sub)


@router.delete("/subscriptions/{subscription_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unsubscribe_push(
    subscription_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    await rate_limiter.check(f"push_sub_write:{user.id}", limit=30, window_seconds=60)
    await deactivate_subscription(db, subscription_id=subscription_id, user_id=user.id)


@router.post("/test")
async def send_test_push(
    payload: PushTestRequest | None = Body(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, int]:
    await rate_limiter.check(f"push_test:{user.id}", limit=15, window_seconds=60)
    latest_inc = (
        await db.execute(
            select(Incident).order_by(Incident.last_alert_at.desc()).limit(1)
        )
    ).scalar_one_or_none()
    sev = payload.severity if payload else "P1"
    sent = await dispatch_push_for_incident(
        db,
        incident_id=latest_inc.id if latest_inc else None,
        title=(
            f"#{latest_inc.incident_number} {latest_inc.title}"
            if latest_inc
            else "IntelliTriage Push Diagnostic"
        ),
        body="Web Push delivery is active for this device. Tap to open triage.",
        severity=sev,
        event_type="diagnostic",
        target_user_id=user.id,
        dedup_enabled=False,
    )
    return {"sent": sent}
