"""Phase 8 automated tests for PWA Web Push security, RBAC, lifecycle triggers, and Postgres E2E."""

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import ASGITransport
from pywebpush import WebPushException
from sqlalchemy import select

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.rate_limit import rate_limiter
from app.core.security import generate_api_key
from app.db.session import get_db
from app.main import app
from app.models.incident import Incident
from app.models.notification import ApiKey, NotificationLog, PushSubscription
from app.models.user import User
from app.services import notification_service
from app.services.notification_service import (
    dispatch_push_for_incident,
    dispatch_push_for_incident_background,
)
from app.utils.urls import validate_push_endpoint


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _ScalarsListResult:
    def __init__(self, items: list):
        self._items = items

    def scalars(self):
        return self

    def all(self):
        return self._items


def _make_user(role: str = "responder", email: str | None = None) -> User:
    return User(
        id=uuid.uuid4(),
        email=email or f"{role}-{uuid.uuid4().hex[:6]}@intellitriage.local",
        password_hash="hashed",
        full_name=f"Test {role.title()}",
        role=role,
        is_active=True,
        timezone="UTC",
    )


def test_push_endpoint_ssrf_and_https_validation(monkeypatch) -> None:
    """Push subscription validator blocks insecure schemes, internal IPs, and DNS rebinding."""
    monkeypatch.setattr("app.utils.urls.socket.getaddrinfo", lambda *_a, **_kw: _raise_gaierror())

    assert (
        validate_push_endpoint("https://fcm.googleapis.com/fcm/send/device-token-1")
        == "https://fcm.googleapis.com/fcm/send/device-token-1"
    )
    assert (
        validate_push_endpoint("https://updates.push.services.mozilla.com/wpush/v2/abc123")
        == "https://updates.push.services.mozilla.com/wpush/v2/abc123"
    )
    assert (
        validate_push_endpoint("https://web.push.apple.com/Q/subscription-id")
        == "https://web.push.apple.com/Q/subscription-id"
    )

    blocked = [
        "",
        "http://fcm.googleapis.com/fcm/send/insecure",
        "https://127.0.0.1/fcm/send/local",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.8/push",
        "https://192.168.1.50/push",
        "https://[::1]/push",
        "https://localhost/push",
        "https://internal.cluster.local/push",
        "https://user:pass@fcm.googleapis.com/fcm/send/abc",
        "https://fcm.googleapis.com:8443/fcm/send/abc",
        "https://unknown-unresolvable.invalid/push",
    ]
    for url in blocked:
        assert validate_push_endpoint(url) is None, f"Expected SSRF validator to block {url!r}"

    # DNS rebinding returning loopback even for allowlisted vendor host must fail closed
    monkeypatch.setattr(
        "app.utils.urls.socket.getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("127.0.0.1", 443))],
    )
    assert validate_push_endpoint("https://fcm.googleapis.com/fcm/send/rebind") is None


def _raise_gaierror():
    import socket

    raise socket.gaierror("offline DNS")


@pytest.mark.asyncio
async def test_push_subscription_endpoint_validation_rbac_and_rate_limit(monkeypatch) -> None:
    """Validate HTTP 422 on invalid endpoints, RBAC per role, and rate limit 429 enforcement."""
    await rate_limiter.reset()
    viewer = _make_user("viewer")
    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(None))
    db.add = MagicMock()
    db.commit = AsyncMock()

    async def _fake_refresh(obj):
        obj.id = obj.id or uuid.uuid4()
        now = datetime.now(UTC)
        obj.created_at = now
        obj.updated_at = now
        obj.last_seen_at = now

    db.refresh = AsyncMock(side_effect=_fake_refresh)

    async def _fake_db():
        yield db

    try:
        # Unauthenticated request rejected with 401
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as unauth_client:
            res_unauth = await unauth_client.get("/api/v1/push/vapid-public-key")
            assert res_unauth.status_code == 401

        app.dependency_overrides[get_current_user] = lambda: viewer
        app.dependency_overrides[get_db] = _fake_db

        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # SSRF / non-HTTPS endpoints rejected with 422
            bad_res = await client.post(
                "/api/v1/push/subscriptions",
                json={
                    "endpoint": "https://127.0.0.1/internal-push",
                    "keys": {"p256dh": "p256dh-test-key", "auth": "auth-test-key"},
                    "platform": "web",
                },
            )
            assert bad_res.status_code == 422

            # Valid authenticated viewer subscription succeeds
            ok_res = await client.post(
                "/api/v1/push/subscriptions",
                json={
                    "endpoint": "https://fcm.googleapis.com/fcm/send/viewer-device-1",
                    "keys": {"p256dh": "p256dh-test-key", "auth": "auth-test-key"},
                    "platform": "android_pwa",
                    "min_severity": "P3",
                    "notify_on_resolved": True,
                },
            )
            assert ok_res.status_code == 201
            assert ok_res.json()["min_severity"] == "P3"

            # Pre-fill the 30-request window and confirm the 31st endpoint call returns HTTP 429
            await rate_limiter.reset()
            for _ in range(30):
                await rate_limiter.check(
                    f"push_sub_write:{viewer.id}", limit=30, window_seconds=60
                )
            rate_res = await client.post(
                "/api/v1/push/subscriptions",
                json={
                    "endpoint": "https://fcm.googleapis.com/fcm/send/viewer-device-burst",
                    "keys": {"p256dh": "p256dh-test-key", "auth": "auth-test-key"},
                    "platform": "android_pwa",
                },
            )
            assert rate_res.status_code == 429
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()


def test_pwa_manifest_icons_offline_html_and_sw_on_disk() -> None:
    """Validate PWA manifest, icon assets, offline fallback, and strict non-API SW policy."""
    frontend_root = Path(__file__).resolve().parents[2] / "frontend"
    manifest_path = frontend_root / "public" / "manifest.webmanifest"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert "IntelliTriage" in manifest["name"]
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/incidents"
    assert manifest["theme_color"] == "#0f172a"
    assert manifest["background_color"] == "#020617"
    assert len(manifest["icons"]) >= 3
    for icon in manifest["icons"]:
        icon_file = frontend_root / "public" / icon["src"].lstrip("/")
        assert icon_file.is_file()
        assert icon_file.stat().st_size > 0

    offline_html = (frontend_root / "public" / "offline.html").read_text(encoding="utf-8")
    assert "IntelliTriage Requires Connectivity" in offline_html
    assert "never cached locally" in offline_html
    assert "Cached Incidents" not in offline_html

    sw_ts = (frontend_root / "src" / "sw.ts").read_text(encoding="utf-8")
    assert 'caches.delete("intellitriage-api-reads")' in sw_ts
    assert 'cacheName: "intellitriage-api-reads"' not in sw_ts
    assert "new NetworkOnly()" in sw_ts


@pytest.mark.asyncio
async def test_webpush_expired_410_deactivates_and_scrubs_secrets_from_logs(monkeypatch) -> None:
    """Expired 410/404 responses deactivate subscription and scrub tokens/URLs from DB & logs."""
    settings = get_settings()
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "test-pub-vapid-123")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "SUPER-SECRET-VAPID-PRIVATE-KEY")

    secret_endpoint = "https://fcm.googleapis.com/fcm/send/SECRET-SUBSCRIPTION-TOKEN"
    sub = PushSubscription(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        endpoint=secret_endpoint,
        p256dh="secret-p256dh",
        auth="secret-auth",
        platform="desktop_pwa",
        min_severity="P2",
        notify_on_resolved=True,
        is_active=True,
        last_seen_at=datetime.now(UTC),
    )

    added_records: list = []
    db = MagicMock()
    db.execute = AsyncMock(side_effect=[_ScalarsListResult([sub]), _ScalarResult(None)])
    db.add = MagicMock(side_effect=added_records.append)
    db.commit = AsyncMock()

    warning_events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        notification_service.logger,
        "warning",
        lambda event, **kw: warning_events.append((event, kw)),
    )

    fake_resp = SimpleNamespace(status_code=410)
    exc = WebPushException(
        f"Push failed 410 at {secret_endpoint} with SUPER-SECRET",
        response=fake_resp,
    )

    def _raise_410(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(notification_service, "_send_single_webpush", _raise_410)

    sent = await dispatch_push_for_incident(
        db,
        incident_id=uuid.uuid4(),
        title="#88 Disk Full",
        body="Critical alert",
        severity="P1",
        event_type="created",
    )
    assert sent == 0
    assert sub.is_active is False
    assert len(added_records) == 1
    log_row: NotificationLog = added_records[0]
    assert log_row.status == "failed"
    assert log_row.error_message == "WebPush HTTP 410"
    assert "SECRET-SUBSCRIPTION-TOKEN" not in (log_row.error_message or "")
    assert "SUPER-SECRET" not in (log_row.error_message or "")

    assert len(warning_events) == 1
    ev_name, ev_kw = warning_events[0]
    assert ev_name == "webpush_delivery_failed"
    assert ev_kw == {"status_code": 410, "deactivated": True, "error_type": "WebPushException"}


@pytest.mark.asyncio
async def test_webhook_and_resolve_dispatch_p3_and_resolved_push(monkeypatch) -> None:
    """P3 severity alerts and incident resolution trigger Web Push for matching subscriptions."""
    inc_id = uuid.uuid4()
    fake_inc = SimpleNamespace(
        id=inc_id,
        incident_number=99,
        title="Elevated Queue Depth",
        summary="RabbitMQ queue rising",
        severity="P3",
        status="resolved",
        service_id=None,
        alert_count=1,
        firing_alert_count=0,
    )

    class _FakeFactoryCtx:
        def __init__(self, db_session):
            self._db = db_session

        async def __aenter__(self):
            return self._db

        async def __aexit__(self, *_args):
            return False

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(return_value=_ScalarResult(fake_inc))
    fake_db.commit = AsyncMock()

    dispatched_calls: list[dict] = []

    async def _fake_dispatch_push(_db, **kwargs):
        dispatched_calls.append(kwargs)
        return 1

    monkeypatch.setattr(
        notification_service,
        "get_session_factory",
        lambda: (lambda: _FakeFactoryCtx(fake_db)),
    )
    monkeypatch.setattr(notification_service, "dispatch_push_for_incident", _fake_dispatch_push)

    await dispatch_push_for_incident_background(inc_id, "resolved")
    assert len(dispatched_calls) == 1
    assert dispatched_calls[0]["incident_id"] == inc_id
    assert dispatched_calls[0]["event_type"] == "resolved"
    assert dispatched_calls[0]["severity"] == "P3"

    # Also verify webhooks._dispatch_push_background dispatches P3 (not limited to P1/P2)
    from app.api.v1 import webhooks as webhooks_mod

    wh_push_calls: list[dict] = []

    async def _fake_wh_push(_db, **kwargs):
        wh_push_calls.append(kwargs)
        return 1

    monkeypatch.setattr(
        webhooks_mod,
        "get_session_factory",
        lambda: (lambda: _FakeFactoryCtx(fake_db)),
    )
    monkeypatch.setattr(webhooks_mod, "dispatch_push_for_incident", _fake_wh_push)
    monkeypatch.setattr(
        webhooks_mod,
        "dispatch_slack_for_incident",
        AsyncMock(return_value={"delivered": False}),
    )
    monkeypatch.setattr(webhooks_mod.event_bus, "publish_in_tx", AsyncMock())

    await webhooks_mod._dispatch_push_background(
        [
            {
                "incident_id": str(inc_id),
                "incident_number": 99,
                "title": "P3",
                "severity": "P3",
                "event": "created",
            }
        ]
    )
    assert len(wh_push_calls) == 1
    assert wh_push_calls[0]["severity"] == "P3"


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_pg_push_subscription_lifecycle_dedup_and_rbac(
    pg_db,
    pg_session_factory,
    monkeypatch,
) -> None:
    """Full PostgreSQL E2E for push CRUD, ownership isolation, P3/resolved delivery, dedup & 410."""
    settings = get_settings()
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "pg-e2e-public-key")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "pg-e2e-private-key-secret")
    await rate_limiter.reset()

    alice = _make_user("responder", "alice-p8@intellitriage.local")
    bob = _make_user("viewer", "bob-p8@intellitriage.local")
    pg_db.add_all([alice, bob])
    await pg_db.flush()

    plaintext_key, prefix, key_hash = generate_api_key()
    pg_db.add(
        ApiKey(
            name="p8-prom",
            key_prefix=prefix,
            key_hash=key_hash,
            scopes=["ingest:alerts"],
            created_by=alice.id,
            is_active=True,
        )
    )
    await pg_db.commit()

    delivered_payloads: list[tuple[str, dict]] = []
    simulate_gone = {"enabled": False}

    def _capture_send(sub_info: dict, payload_json: str, *_args) -> int:
        if simulate_gone["enabled"]:
            raise WebPushException("Gone", response=SimpleNamespace(status_code=410))
        delivered_payloads.append((sub_info["endpoint"], json.loads(payload_json)))
        return 201

    monkeypatch.setattr(notification_service, "_send_single_webpush", _capture_send)

    async def _override_db():
        yield pg_db

    current_user_box = {"user": alice}
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: current_user_box["user"]

    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # 1. Alice registers P3+ with notify_on_resolved=True
            res_a = await client.post(
                "/api/v1/push/subscriptions",
                json={
                    "endpoint": "https://fcm.googleapis.com/fcm/send/alice-android-1",
                    "keys": {"p256dh": "alice-p256dh-1234", "auth": "alice-auth-1234"},
                    "platform": "android_pwa",
                    "min_severity": "P3",
                    "notify_on_resolved": True,
                },
            )
            assert res_a.status_code == 201
            alice_sub_id = uuid.UUID(res_a.json()["id"])

            # 2. Bob registers P1 only, notify_on_resolved=False
            current_user_box["user"] = bob
            res_b = await client.post(
                "/api/v1/push/subscriptions",
                json={
                    "endpoint": "https://updates.push.services.mozilla.com/wpush/v2/bob-desktop-1",
                    "keys": {"p256dh": "bob-p256dh-1234", "auth": "bob-auth-1234"},
                    "platform": "desktop_pwa",
                    "min_severity": "P1",
                    "notify_on_resolved": False,
                },
            )
            assert res_b.status_code == 201
            bob_sub_id = uuid.UUID(res_b.json()["id"])

            # Bob cannot mutate or delete Alice's subscription
            assert (
                await client.patch(
                    f"/api/v1/push/subscriptions/{alice_sub_id}",
                    json={"min_severity": "P1"},
                )
            ).status_code == 404
            assert (
                await client.delete(f"/api/v1/push/subscriptions/{alice_sub_id}")
            ).status_code == 404

            # 3. Ingest P3 warning alert via real webhook API -> persists incident in PG
            ingest_res = await client.post(
                "/api/v1/webhooks/prometheus",
                headers={"Authorization": f"Bearer {plaintext_key}"},
                json={
                    "version": "4",
                    "status": "firing",
                    "alerts": [
                        {
                            "status": "firing",
                            "labels": {
                                "alertname": "DiskLatencyWarning",
                                "severity": "warning",
                                "service": "storage-api",
                                "env": "prod",
                            },
                            "annotations": {"summary": "Disk p95 read latency elevated"},
                            "startsAt": datetime.now(UTC).isoformat(),
                        }
                    ],
                },
            )
            assert ingest_res.status_code == 201
            inc_id = uuid.UUID(ingest_res.json()["outcomes"][0]["incident_id"])
            inc_obj = (
                await pg_db.execute(select(Incident).where(Incident.id == inc_id))
            ).scalar_one()

            # 4. Created P3 push reaches ONLY Alice (Bob is P1-only) and deduplicates repeats
            sent_first = await dispatch_push_for_incident(
                pg_db,
                incident_id=inc_obj.id,
                title=f"#{inc_obj.incident_number} {inc_obj.title}",
                body="Incident created (P3)",
                severity="P3",
                event_type="created",
            )
            assert sent_first == 1
            assert len(delivered_payloads) == 1
            assert delivered_payloads[0][0].endswith("alice-android-1")
            assert delivered_payloads[0][1]["url"] == f"/incidents/{inc_id}"

            sent_dup = await dispatch_push_for_incident(
                pg_db,
                incident_id=inc_obj.id,
                title=f"#{inc_obj.incident_number} {inc_obj.title}",
                body="Incident created (P3)",
                severity="P3",
                event_type="created",
            )
            assert sent_dup == 0

            # 5. Resolved P1 push reaches ONLY Alice (Bob has notify_on_resolved=False)
            sent_res = await dispatch_push_for_incident(
                pg_db,
                incident_id=inc_obj.id,
                title=f"#{inc_obj.incident_number} {inc_obj.title}",
                body="Incident resolved",
                severity="P1",
                event_type="resolved",
            )
            assert sent_res == 1
            assert len(delivered_payloads) == 2

            # 6. Simulate 410 Gone on Alice's test push -> Postgres deactivates Alice's sub
            current_user_box["user"] = alice
            simulate_gone["enabled"] = True
            test_res = await client.post("/api/v1/push/test", json={"severity": "P1"})
            assert test_res.status_code == 200
            assert test_res.json() == {"sent": 0}

            alice_list = await client.get("/api/v1/push/subscriptions")
            assert alice_list.status_code == 200
            assert alice_list.json() == []

            failed_log = (
                await pg_db.execute(
                    select(NotificationLog)
                    .where(NotificationLog.user_id == alice.id)
                    .where(NotificationLog.status == "failed")
                )
            ).scalar_one()
            assert failed_log.error_message == "WebPush HTTP 410"

            # 7. Bob explicitly unsubscribes via DELETE -> 204 and row deactivated in PG
            current_user_box["user"] = bob
            del_res = await client.delete(f"/api/v1/push/subscriptions/{bob_sub_id}")
            assert del_res.status_code == 204
            bob_row = (
                await pg_db.execute(
                    select(PushSubscription).where(PushSubscription.id == bob_sub_id)
                )
            ).scalar_one()
            assert bob_row.is_active is False

            # Check /vapid-public-key never leaks private key
            vapid_res = await client.get("/api/v1/push/vapid-public-key")
            assert vapid_res.status_code == 200
            assert vapid_res.json() == {"public_key": "pg-e2e-public-key", "enabled": True}
            assert "pg-e2e-private-key-secret" not in vapid_res.text
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()
