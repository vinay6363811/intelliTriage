"""Backend automated tests for VAPID Web Push, preferences, dedup, and deep links."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import ASGITransport

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.db.session import get_db
from app.main import app
from app.models.user import User
from app.schemas.push import PushSubscriptionUpdate
from app.services.notification_service import (
    build_webpush_payload,
    dispatch_push_for_incident,
    update_subscription_preferences,
)


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _ScalarsListResult:
    def __init__(self, items):
        self._items = items

    def scalars(self):
        return self

    def all(self):
        return self._items


def _make_user() -> User:
    return User(
        id=uuid.uuid4(),
        email="oncall@intellitriage.local",
        password_hash="x",
        full_name="On-Call Engineer",
        role="responder",
        is_active=True,
        timezone="UTC",
    )


def test_build_webpush_payload_links_directly_to_incident() -> None:
    inc_id = uuid.uuid4()
    payload = build_webpush_payload(
        incident_id=inc_id,
        title="#12 Checkout 5xx Spike",
        body="Critical P1 incident requires triage.",
        severity="P1",
    )
    assert payload["title"] == "[P1] #12 Checkout 5xx Spike"
    assert payload["url"] == f"/incidents/{inc_id}"
    assert payload["incident_id"] == str(inc_id)
    assert payload["tag"] == f"incident-{inc_id}"


@pytest.mark.asyncio
async def test_vapid_public_key_endpoint_never_leaks_private_key(monkeypatch) -> None:
    user = _make_user()
    settings = get_settings()
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "test-public-vapid-key")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "super-secret-private-key")

    app.dependency_overrides[get_current_user] = lambda: user
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            res = await client.get("/api/v1/push/vapid-public-key")
            assert res.status_code == 200
            data = res.json()
            assert data == {"public_key": "test-public-vapid-key", "enabled": True}
            assert "super-secret-private-key" not in res.text
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_dispatch_push_honors_preferences_and_prevents_duplicates(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "pub-key")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "priv-key")

    sent_calls: list[dict] = []

    def _fake_send(sub_info, payload_json, priv_key, subject):
        sent_calls.append({"endpoint": sub_info["endpoint"], "payload": payload_json})
        return 201

    monkeypatch.setattr("app.services.notification_service._send_single_webpush", _fake_send)

    user_id = uuid.uuid4()
    inc_id = uuid.uuid4()

    sub_p1_android = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=user_id,
        endpoint="https://fcm.googleapis.com/fcm/send/android-device-1",
        p256dh="p256dh_key_android",
        auth="auth_key_android",
        platform="android_pwa",
        min_severity="P1",
        notify_on_resolved=False,
        is_active=True,
    )
    sub_p3_desktop = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=user_id,
        endpoint="https://updates.push.services.mozilla.com/desktop-1",
        p256dh="p256dh_key_desktop",
        auth="auth_key_desktop",
        platform="desktop_pwa",
        min_severity="P3",
        notify_on_resolved=True,
        is_active=True,
    )

    # 1. Dispatch P2 incident -> only desktop P3+ receives it; P1-only Android skips it
    db = MagicMock()
    db.execute = AsyncMock(
        side_effect=[
            _ScalarsListResult([sub_p1_android, sub_p3_desktop]),
            _ScalarResult(None),  # no prior dedup entry for sub_p3_desktop
        ]
    )
    db.add = MagicMock()
    db.commit = AsyncMock()

    sent = await dispatch_push_for_incident(
        db,
        incident_id=inc_id,
        title="#55 API Latency Regression",
        body="High severity latency regression",
        severity="P2",
        event_type="created",
    )
    assert sent == 1
    assert len(sent_calls) == 1
    assert sent_calls[0]["endpoint"] == sub_p3_desktop.endpoint

    # 2. Re-dispatching identical (incident, event_type, severity) is deduplicated!
    db2 = MagicMock()
    db2.execute = AsyncMock(
        side_effect=[
            _ScalarsListResult([sub_p3_desktop]),
            _ScalarResult(uuid.uuid4()),  # prior sent NotificationLog found!
        ]
    )
    db2.add = MagicMock()
    db2.commit = AsyncMock()

    dup_sent = await dispatch_push_for_incident(
        db2,
        incident_id=inc_id,
        title="#55 API Latency Regression",
        body="High severity latency regression",
        severity="P2",
        event_type="created",
    )
    assert dup_sent == 0
    assert len(sent_calls) == 1
    db2.add.assert_not_called()

    # 3. Resolved notification respects notify_on_resolved preference
    db3 = MagicMock()
    db3.execute = AsyncMock(
        side_effect=[
            _ScalarsListResult([sub_p1_android, sub_p3_desktop]),
            _ScalarResult(None),
        ]
    )
    db3.add = MagicMock()
    db3.commit = AsyncMock()

    res_sent = await dispatch_push_for_incident(
        db3,
        incident_id=inc_id,
        title="#55 API Latency Regression",
        body="Incident resolved",
        severity="P2",
        event_type="resolved",
    )
    assert res_sent == 1
    assert len(sent_calls) == 2


@pytest.mark.asyncio
async def test_patch_subscription_preferences_endpoint() -> None:
    user = _make_user()
    sub_id = uuid.uuid4()
    sub_row = SimpleNamespace(
        id=sub_id,
        user_id=user.id,
        platform="android_pwa",
        endpoint="https://fcm.googleapis.com/fcm/send/abc",
        min_severity="P2",
        notify_on_resolved=False,
        is_active=True,
        last_seen_at=datetime.now(UTC),
        created_at=datetime.now(UTC),
    )

    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(sub_row))
    db.commit = AsyncMock()
    db.refresh = AsyncMock()

    async def _fake_db():
        yield db

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            res = await client.patch(
                f"/api/v1/push/subscriptions/{sub_id}",
                json={"min_severity": "P1", "notify_on_resolved": True},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["min_severity"] == "P1"
            assert body["notify_on_resolved"] is True
    finally:
        app.dependency_overrides.clear()

    # Direct service helper verification too
    updated = await update_subscription_preferences(
        db,
        subscription_id=sub_id,
        user_id=user.id,
        payload=PushSubscriptionUpdate(min_severity="P3", notify_on_resolved=False),
    )
    assert updated.min_severity == "P3"
    assert updated.notify_on_resolved is False
