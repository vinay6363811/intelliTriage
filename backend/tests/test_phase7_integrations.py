"""Phase 7 automated tests for Alert Simulator, Prometheus v4, Slack retries/SSRF, and DB E2E."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from app.api.deps import get_current_user
from app.core.security import generate_api_key
from app.db.session import get_db
from app.main import app
from app.models.alert import Alert
from app.models.incident import Incident
from app.models.notification import ApiKey, IntegrationConfig, NotificationLog
from app.models.service import Service
from app.models.user import User
from app.services.slack_service import dispatch_slack_for_incident
from app.utils.urls import mask_webhook_url, validate_outbound_webhook_url


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def scalar_one(self):
        return self._value


def _make_user(role: str = "admin") -> User:
    return User(
        id=uuid.uuid4(),
        email=f"{role}@intellitriage.local",
        password_hash="hashed",
        full_name=f"Test {role.title()}",
        role=role,
        is_active=True,
        timezone="UTC",
    )


def test_outbound_webhook_ssrf_blocks_private_loopback_http_and_unlisted_hosts(monkeypatch) -> None:
    """Validate SSRF protection across schemes, internal IPs, userinfo, and DNS resolution."""
    allowed = ["hooks.slack.com", "hooks.slack-gov.com"]

    assert (
        validate_outbound_webhook_url(
            "https://hooks.slack.com/services/T1/B1/SECRET99",
            allowed_hosts=allowed,
        )
        == "https://hooks.slack.com/services/T1/B1/SECRET99"
    )
    assert (
        mask_webhook_url("https://hooks.slack.com/services/T1/B1/SECRET99")
        == "https://hooks.slack.com/****"
    )

    bad_urls = [
        None,
        "",
        "http://hooks.slack.com/services/T1/B1/SECRET",
        "javascript:alert(1)",
        "https://user:pass@hooks.slack.com/services/T1/B1/SECRET",
        "https://hooks.slack.com:8443/services/T1/B1/SECRET",
        "https://127.0.0.1/services/hook",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/webhook",
        "https://[::1]/webhook",
        "https://localhost/webhook",
        "https://internal.service.local/hook",
        "https://attacker.example.com/services/T1/B1/SECRET",
    ]
    for bad in bad_urls:
        assert validate_outbound_webhook_url(bad, allowed_hosts=allowed) is None, (
            f"Expected SSRF validator to block {bad!r}"
        )

    # DNS resolving allowlisted hostname to private loopback must also fail closed
    monkeypatch.setattr(
        "app.utils.urls.socket.getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("127.0.0.1", 443))],
    )
    assert (
        validate_outbound_webhook_url(
            "https://hooks.slack.com/services/T1/B1/SECRET",
            allowed_hosts=allowed,
        )
        is None
    )


@pytest.mark.asyncio
async def test_slack_retries_transient_503_and_network_errors_cleanly(monkeypatch) -> None:
    """Retry 5xx/network errors up to 3 attempts with backoff and record attempt_count."""
    from app.core.security import encrypt_secret

    cfg_row = SimpleNamespace(
        provider="slack",
        webhook_url_encrypted=encrypt_secret("https://hooks.slack.com/services/T1/B1/SECRET"),
        is_enabled=True,
        channel_name="#incidents",
        min_severity="P2",
        extra_config={"events": {"created": True}},
    )
    db = MagicMock()
    db.execute = AsyncMock(side_effect=[_ScalarResult(cfg_row), _ScalarResult(None)])
    db.add = MagicMock()
    db.commit = AsyncMock()

    attempts_seen = 0

    class _FlakyHttpClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url: str, json: dict):
            nonlocal attempts_seen
            attempts_seen += 1
            if attempts_seen == 1:
                return httpx.Response(503, text="Service Unavailable")
            if attempts_seen == 2:
                raise httpx.ReadTimeout("timed out")
            return httpx.Response(200, text="ok")

    sleep_mock = AsyncMock()
    monkeypatch.setattr("app.services.slack_service.httpx.AsyncClient", _FlakyHttpClient)
    monkeypatch.setattr("app.services.slack_service.asyncio.sleep", sleep_mock)

    res = await dispatch_slack_for_incident(
        db,
        incident_id=uuid.uuid4(),
        incident_number=31,
        title="Transient Slack Outage Retry",
        summary="Retry verification",
        severity="P1",
        status="triggered",
        affected_services=["checkout-api"],
        alert_count=2,
        firing_alert_count=2,
        event_type="created",
    )

    assert res["delivered"] is True
    assert res["attempts"] == 3
    assert attempts_seen == 3
    assert sleep_mock.await_count == 2
    added_log = db.add.call_args.args[0]
    assert added_log.status == "sent"
    assert added_log.attempt_count == 3


@pytest.mark.asyncio
async def test_slack_non_retry_on_400_and_secret_scrubbing_on_network_failure(monkeypatch) -> None:
    """Never retry permanent 400 errors and never store/log secret webhook URLs on failures."""
    from app.core.security import encrypt_secret

    secret_url = "https://hooks.slack.com/services/T99/B99/SUPERSECRETTOKEN"
    cfg_row = SimpleNamespace(
        provider="slack",
        webhook_url_encrypted=encrypt_secret(secret_url),
        is_enabled=True,
        channel_name="#incidents",
        min_severity="P2",
        extra_config={},
    )

    # 1. Permanent HTTP 400 stops after 1 attempt
    db1 = MagicMock()
    db1.execute = AsyncMock(side_effect=[_ScalarResult(cfg_row), _ScalarResult(None)])
    db1.add = MagicMock()
    db1.commit = AsyncMock()

    calls_400 = 0

    class _Client400:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url: str, json: dict):
            nonlocal calls_400
            calls_400 += 1
            return httpx.Response(400, text="invalid_payload")

    monkeypatch.setattr("app.services.slack_service.httpx.AsyncClient", _Client400)
    res_400 = await dispatch_slack_for_incident(
        db1,
        incident_id=uuid.uuid4(),
        incident_number=32,
        title="Bad Payload Test",
        summary=None,
        severity="P1",
        status="triggered",
        affected_services=["api"],
        alert_count=1,
        firing_alert_count=1,
        event_type="created",
    )
    assert res_400["delivered"] is False
    assert res_400["attempts"] == 1
    assert calls_400 == 1
    assert secret_url not in (res_400["reason"] or "")

    # 2. TransportError mentioning secret URL must never leak secret URL in NotificationLog
    db2 = MagicMock()
    db2.execute = AsyncMock(side_effect=[_ScalarResult(cfg_row), _ScalarResult(None)])
    db2.add = MagicMock()
    db2.commit = AsyncMock()

    class _ClientErr:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url: str, json: dict):
            raise httpx.ConnectError(f"Failed connecting to {url}")

    monkeypatch.setattr("app.services.slack_service.httpx.AsyncClient", _ClientErr)
    monkeypatch.setattr("app.services.slack_service.asyncio.sleep", AsyncMock())
    res_err = await dispatch_slack_for_incident(
        db2,
        incident_id=uuid.uuid4(),
        incident_number=33,
        title="Network Error Redaction",
        summary=None,
        severity="P1",
        status="triggered",
        affected_services=["api"],
        alert_count=1,
        firing_alert_count=1,
        event_type="created",
    )
    assert res_err["delivered"] is False
    assert res_err["attempts"] == 3
    assert "SUPERSECRETTOKEN" not in res_err["reason"]
    added = db2.add.call_args.args[0]
    assert "SUPERSECRETTOKEN" not in (added.error_message or "")


@pytest.mark.asyncio
async def test_slack_respects_event_preferences_across_lifecycle(monkeypatch) -> None:
    """Honor per-event Slack notification toggles (created/escalated/acknowledged/resolved)."""
    from app.core.security import encrypt_secret

    cfg_row = SimpleNamespace(
        provider="slack",
        webhook_url_encrypted=encrypt_secret("https://hooks.slack.com/services/T1/B1/SECRET"),
        is_enabled=True,
        channel_name="#incidents",
        min_severity="P2",
        extra_config={
            "events": {
                "created": True,
                "escalated": True,
                "acknowledged": True,
                "resolved": False,
            }
        },
    )
    db = MagicMock()
    db.execute = AsyncMock(
        side_effect=[
            _ScalarResult(cfg_row),
            _ScalarResult(None),
            _ScalarResult(cfg_row),
            _ScalarResult(None),
        ]
    )
    db.add = MagicMock()
    db.commit = AsyncMock()

    class _OkClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url: str, json: dict):
            return httpx.Response(200, text="ok")

    monkeypatch.setattr("app.services.slack_service.httpx.AsyncClient", _OkClient)
    inc_id = uuid.uuid4()

    skipped = await dispatch_slack_for_incident(
        db,
        incident_id=inc_id,
        incident_number=40,
        title="Resolved Event Filtered",
        summary=None,
        severity="P1",
        status="resolved",
        affected_services=["checkout-api"],
        alert_count=1,
        firing_alert_count=0,
        event_type="resolved",
    )
    assert skipped["delivered"] is False
    assert skipped["mode"] == "skipped_preference"

    sent_ack = await dispatch_slack_for_incident(
        db,
        incident_id=inc_id,
        incident_number=40,
        title="Acknowledged Notification",
        summary=None,
        severity="P1",
        status="acknowledged",
        affected_services=["checkout-api"],
        alert_count=1,
        firing_alert_count=1,
        event_type="acknowledged",
    )
    assert sent_ack["delivered"] is True
    assert sent_ack["mode"] == "live"


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_phase7_alertmanager_simulator_and_slack_e2e(pg_db, monkeypatch) -> None:
    """Full PostgreSQL E2E for Alertmanager v4, /webhooks/simulate, Slack DB config & logs."""
    admin = _make_user("admin")
    responder = _make_user("responder")
    pg_db.add_all([admin, responder])

    svc = Service(slug="payment-gateway", name="Payment Gateway", default_severity="P1")
    pg_db.add(svc)

    plaintext_key, prefix, key_hash = generate_api_key()
    pg_db.add(
        ApiKey(
            name="Phase 7 Prometheus Key",
            key_prefix=prefix,
            key_hash=key_hash,
            scopes=["ingest:alerts"],
            is_active=True,
        )
    )
    await pg_db.commit()
    await pg_db.refresh(admin)
    await pg_db.refresh(responder)

    delivered_slack_payloads: list[dict] = []

    class _FakeSlackClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url: str, json: dict):
            delivered_slack_payloads.append({"url": url, "json": json})
            return httpx.Response(200, text="ok")

    real_async_client = httpx.AsyncClient
    monkeypatch.setattr("app.services.slack_service.httpx.AsyncClient", _FakeSlackClient)
    monkeypatch.setattr("app.api.v1.webhooks._dispatch_push_background", AsyncMock())

    async def _override_db():
        yield pg_db

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: admin

    try:
        async with real_async_client(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # 1. SSRF URL rejected cleanly
            bad_put = await client.put(
                "/api/v1/integrations/slack",
                json={
                    "webhook_url": "https://169.254.169.254/latest/meta-data",
                    "channel_name": "#incidents",
                    "min_severity": "P3",
                    "is_enabled": True,
                },
            )
            assert bad_put.status_code == 400

            # 2. Save valid Slack webhook with preferences (never echoes raw URL back)
            secret_slack_url = "https://hooks.slack.com/services/TPG7/BPG7/PHASE7SECRET"
            good_put = await client.put(
                "/api/v1/integrations/slack",
                json={
                    "webhook_url": secret_slack_url,
                    "channel_name": "#ops-p7",
                    "min_severity": "P3",
                    "is_enabled": True,
                    "event_preferences": {
                        "created": True,
                        "escalated": True,
                        "acknowledged": True,
                        "resolved": True,
                    },
                },
            )
            assert good_put.status_code == 200
            put_json = good_put.json()
            assert put_json["configured"] is True
            assert put_json["masked_webhook_url"] == "https://hooks.slack.com/****"
            assert "PHASE7SECRET" not in json.dumps(put_json)
            assert put_json["event_preferences"]["acknowledged"] is True

            # Verify IntegrationConfig persisted encrypted URL (never plaintext)
            cfg_row = (
                await pg_db.execute(
                    select(IntegrationConfig).where(IntegrationConfig.provider == "slack")
                )
            ).scalar_one()
            assert cfg_row.webhook_url_encrypted is not None
            assert "PHASE7SECRET" not in cfg_row.webhook_url_encrypted

            # 3. Invalid webhook Bearer token -> 401
            unauth = await client.post(
                "/api/v1/webhooks/prometheus",
                headers={"Authorization": "Bearer wrong-key"},
                json={"version": "4", "alerts": [{"labels": {"alertname": "X"}}]},
            )
            assert unauth.status_code == 401

            # 4. Multi-alert Alertmanager v4 batch (firing critical + warning) via real webhook
            t0 = datetime.now(UTC) - timedelta(minutes=2)
            am_batch = {
                "version": "4",
                "receiver": "intellitriage-webhook",
                "status": "firing",
                "commonLabels": {
                    "env": "prod",
                    "cluster": "us-east-1",
                    "service": "payment-gateway",
                },
                "alerts": [
                    {
                        "status": "firing",
                        "labels": {
                            "alertname": "PaymentGateway5xx",
                            "severity": "critical",
                            "instance": "pay-01",
                        },
                        "annotations": {"summary": "5xx > 12%"},
                        "startsAt": t0.isoformat(),
                    },
                    {
                        "status": "firing",
                        "labels": {
                            "alertname": "PaymentGatewayLatency",
                            "severity": "warning",
                            "instance": "pay-01",
                        },
                        "annotations": {"summary": "p99 > 2s"},
                        "startsAt": (t0 + timedelta(seconds=15)).isoformat(),
                    },
                ],
            }
            ingest_res = await client.post(
                "/api/v1/webhooks/prometheus",
                headers={"Authorization": f"Bearer {plaintext_key}"},
                json=am_batch,
            )
            assert ingest_res.status_code == 201
            ingest_body = ingest_res.json()
            assert ingest_body["created_incidents"] == 1
            assert ingest_body["attached_alerts"] == 1
            inc_id = uuid.UUID(ingest_body["outcomes"][0]["incident_id"])

            # Verify preserved startsAt
            stored_alert = (
                await pg_db.execute(
                    select(Alert).where(Alert.alert_name == "PaymentGateway5xx")
                )
            ).scalar_one()
            assert abs((stored_alert.starts_at - t0).total_seconds()) < 1.0

            # 5. Simulator API endpoint injects resolved Alertmanager batch clearing firing alerts
            app.dependency_overrides[get_current_user] = lambda: responder
            sim_resolved = await client.post(
                "/api/v1/webhooks/simulate",
                json={
                    "alert_name": "PaymentGateway5xx",
                    "status": "resolved",
                    "severity": "critical",
                    "service": "payment-gateway",
                    "env": "prod",
                    "cluster": "us-east-1",
                    "instance": "pay-01",
                    "repeat_count": 1,
                },
            )
            assert sim_resolved.status_code == 200
            assert sim_resolved.json()["resolved_alerts"] == 1

            # 6. Dispatch Slack across created, acknowledged, and resolved against PostgreSQL
            inc_obj = (
                await pg_db.execute(select(Incident).where(Incident.id == inc_id))
            ).scalar_one()

            for ev_type in ("created", "acknowledged", "resolved"):
                dispatch_res = await dispatch_slack_for_incident(
                    pg_db,
                    incident_id=inc_obj.id,
                    incident_number=inc_obj.incident_number,
                    title=inc_obj.title,
                    summary=inc_obj.summary,
                    severity=inc_obj.severity,
                    status=inc_obj.status,
                    affected_services=["payment-gateway"],
                    alert_count=inc_obj.alert_count,
                    firing_alert_count=inc_obj.firing_alert_count,
                    event_type=ev_type,
                )
                assert dispatch_res["delivered"] is True
                assert dispatch_res["mode"] == "live"

            # Duplicate created notification suppressed via PG NotificationLog
            dup_res = await dispatch_slack_for_incident(
                pg_db,
                incident_id=inc_obj.id,
                incident_number=inc_obj.incident_number,
                title=inc_obj.title,
                summary=inc_obj.summary,
                severity=inc_obj.severity,
                status=inc_obj.status,
                affected_services=["payment-gateway"],
                alert_count=inc_obj.alert_count,
                firing_alert_count=inc_obj.firing_alert_count,
                event_type="created",
            )
            assert dup_res["delivered"] is False
            assert dup_res["mode"] == "deduplicated"

            # 7. Check status & sanitized deliveries endpoints never expose raw secret URL
            status_res = await client.get("/api/v1/integrations/status")
            assert status_res.status_code == 200
            status_json = status_res.json()
            assert status_json["prometheus"]["status"] == "connected"
            assert status_json["slack"]["total_sent"] == 3
            assert status_json["slack"]["masked_webhook_url"] == "https://hooks.slack.com/****"
            assert "PHASE7SECRET" not in json.dumps(status_json)

            deliv_res = await client.get("/api/v1/integrations/slack/deliveries")
            assert deliv_res.status_code == 200
            deliv_json = deliv_res.json()
            assert deliv_json["total_failed"] == 0
            assert len(deliv_json["items"]) == 3
            assert "PHASE7SECRET" not in json.dumps(deliv_json)

            logs = (
                await pg_db.execute(
                    select(NotificationLog).where(NotificationLog.channel == "slack")
                )
            ).scalars().all()
            assert len(logs) == 3
    finally:
        app.dependency_overrides.clear()
