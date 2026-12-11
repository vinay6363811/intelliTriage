"""Automated tests for Slack notifications, deduplication, integrations API & simulator config."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import ASGITransport

from app.api.deps import get_current_user
from app.api.v1 import webhooks as webhooks_mod
from app.core.config import get_settings
from app.core.security import hash_token
from app.db.session import get_db
from app.main import app
from app.models.user import User
from app.schemas.webhook import IngestAlertOutcome, IngestSummaryResponse
from app.services.slack_service import build_slack_incident_payload, dispatch_slack_for_incident


def _make_admin_user() -> User:
    return User(
        id=uuid.uuid4(),
        email="admin@intellitriage.local",
        password_hash="x",
        full_name="Platform Admin",
        role="admin",
        is_active=True,
        timezone="UTC",
    )


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def scalar_one(self):
        return self._value


def test_webhook_rate_limit_supports_1000_alert_simulator_runs() -> None:
    settings = get_settings()
    assert settings.WEBHOOK_RATE_LIMIT_PER_MIN >= 1000


def test_slack_payload_includes_all_required_incident_fields() -> None:
    inc_id = uuid.uuid4()
    payload = build_slack_incident_payload(
        incident_id=inc_id,
        incident_number=42,
        title="Payment Gateway Outage",
        summary="503 errors across checkout-api -> payment-gateway",
        severity="P1",
        status="triggered",
        affected_services=["payment-gateway", "checkout-api"],
        alert_count=12,
        firing_alert_count=10,
        event_type="created",
        channel="#incidents",
    )

    assert payload["channel"] == "#incidents"
    assert "[P1] Incident #42: Payment Gateway Outage" in payload["text"]
    meta = payload["metadata"]
    assert meta["incident_id"] == str(inc_id)
    assert meta["incident_number"] == 42
    assert meta["severity"] == "P1"
    assert meta["affected_services"] == ["payment-gateway", "checkout-api"]
    assert meta["alert_count"] == 12
    assert meta["dashboard_link"].endswith(f"/incidents/{inc_id}")

    blocks_json = str(payload["blocks"])
    assert "#42" in blocks_json
    assert "checkout-api, payment-gateway" in blocks_json
    assert "10 firing / 12 total" in blocks_json
    assert meta["dashboard_link"] in blocks_json


@pytest.mark.asyncio
async def test_slack_missing_credentials_falls_back_to_simulated_mode() -> None:
    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(None))
    db.add = MagicMock()
    db.commit = AsyncMock()

    result = await dispatch_slack_for_incident(
        db,
        incident_id=uuid.uuid4(),
        incident_number=7,
        title="Database Connection Saturation",
        summary="PgBouncer pool 98% full",
        severity="P1",
        status="triggered",
        affected_services=["postgres-primary"],
        alert_count=3,
        firing_alert_count=3,
        event_type="created",
    )

    assert result["delivered"] is False
    assert result["mode"] == "simulated"
    assert "missing" in result["reason"].lower()
    assert result["payload"]["metadata"]["incident_number"] == 7
    db.add.assert_called_once()
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_slack_avoids_duplicate_notifications_via_dedup_tag() -> None:
    inc_id = uuid.uuid4()
    existing_log_id = uuid.uuid4()

    db = MagicMock()
    # 1st query: resolve_slack_runtime_config (no DB config row)
    # 2nd query: dedup_tag check finds prior sent log
    db.execute = AsyncMock(
        side_effect=[
            _ScalarResult(None),
            _ScalarResult(existing_log_id),
        ]
    )
    db.add = MagicMock()
    db.commit = AsyncMock()

    result = await dispatch_slack_for_incident(
        db,
        incident_id=inc_id,
        incident_number=19,
        title="Duplicate Suppression Check",
        summary=None,
        severity="P1",
        status="triggered",
        affected_services=["checkout-api"],
        alert_count=5,
        firing_alert_count=5,
        event_type="created",
        force_simulate=False,
    )

    assert result["delivered"] is False
    assert result["mode"] == "deduplicated"
    assert result["payload"] is None
    db.add.assert_not_called()


@pytest.mark.asyncio
async def test_slack_skips_incident_below_min_severity_threshold() -> None:
    db = MagicMock()
    # Config with P1 threshold (none DB row -> env default P2)
    db.execute = AsyncMock(
        side_effect=[
            _ScalarResult(None),  # IntegrationConfig row
            _ScalarResult(None),  # dedup_tag check
        ]
    )

    result = await dispatch_slack_for_incident(
        db,
        incident_id=uuid.uuid4(),
        incident_number=88,
        title="Low Priority Notice",
        summary=None,
        severity="P4",
        status="triggered",
        affected_services=["api-gateway"],
        alert_count=1,
        firing_alert_count=1,
        event_type="created",
        force_simulate=False,
    )

    assert result["delivered"] is False
    assert result["mode"] == "skipped_severity"


@pytest.mark.asyncio
async def test_slack_live_http_delivery_succeeds_and_logs_sent(monkeypatch) -> None:
    from app.core.security import encrypt_secret

    cfg_row = SimpleNamespace(
        provider="slack",
        webhook_url_encrypted=encrypt_secret("https://hooks.slack.com/services/T1/B1/SECRET"),
        is_enabled=True,
        channel_name="#ops-alerts",
        min_severity="P2",
    )
    db = MagicMock()
    db.execute = AsyncMock(
        side_effect=[
            _ScalarResult(cfg_row),
            _ScalarResult(None),  # no prior dedup entry
        ]
    )
    db.add = MagicMock()
    db.commit = AsyncMock()

    posted_urls: list[str] = []
    posted_bodies: list[dict] = []

    class _FakeHttpClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url: str, json: dict):
            posted_urls.append(url)
            posted_bodies.append(json)
            return httpx.Response(200, text="ok")

    monkeypatch.setattr("app.services.slack_service.httpx.AsyncClient", _FakeHttpClient)

    inc_id = uuid.uuid4()
    result = await dispatch_slack_for_incident(
        db,
        incident_id=inc_id,
        incident_number=101,
        title="Checkout API Outage",
        summary="5xx > 10%",
        severity="P1",
        status="triggered",
        affected_services=["checkout-api"],
        alert_count=4,
        firing_alert_count=4,
        event_type="created",
    )

    assert result["delivered"] is True
    assert result["mode"] == "live"
    assert result["status_code"] == 200
    assert posted_urls == ["https://hooks.slack.com/services/T1/B1/SECRET"]
    assert posted_bodies[0]["channel"] == "#ops-alerts"
    assert posted_bodies[0]["metadata"]["incident_id"] == str(inc_id)
    db.add.assert_called_once()
    added_log = db.add.call_args.args[0]
    assert added_log.status == "sent"
    assert added_log.dedup_tag == f"slack:{inc_id}:created:P1"


@pytest.mark.asyncio
async def test_integrations_status_and_slack_validation_endpoints() -> None:
    admin = _make_admin_user()
    db = MagicMock()
    db.execute = AsyncMock(
        side_effect=[
            _ScalarResult(2),  # active API keys
            _ScalarResult(15),  # ingested prometheus alerts
            _ScalarResult(None),  # last_seen_at
            _ScalarResult(None),  # slack IntegrationConfig
            _ScalarResult(3),  # slack total_sent
            _ScalarResult(None),  # slack last_sent_at
        ]
    )

    async def _fake_db():
        yield db

    app.dependency_overrides[get_current_user] = lambda: admin
    app.dependency_overrides[get_db] = _fake_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            status_res = await client.get("/api/v1/integrations/status")
            assert status_res.status_code == 200
            body = status_res.json()
            assert body["prometheus"]["status"] == "connected"
            assert body["prometheus"]["active_api_keys"] == 2
            assert body["prometheus"]["ingested_alerts"] == 15
            assert len(body["prometheus"]["payload_mapping"]) >= 6
            assert body["slack"]["configured"] is False

            bad_slack = await client.put(
                "/api/v1/integrations/slack",
                json={
                    "webhook_url": "javascript:alert(1)",
                    "channel_name": "#incidents",
                    "min_severity": "P2",
                    "is_enabled": True,
                },
            )
            assert bad_slack.status_code == 400
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_simulator_batch_via_real_webhook_auth_and_prometheus_adapter(monkeypatch) -> None:
    """Verify full POST /api/v1/alerts/webhook path with Bearer ApiKey auth and 10-alert batch."""
    raw_key = "it_live_sim_" + uuid.uuid4().hex
    api_key_obj = SimpleNamespace(
        id=uuid.uuid4(),
        key_prefix="it_live_sim",
        key_hash=hash_token(raw_key),
        is_active=True,
        expires_at=None,
        scopes=["ingest:alerts"],
        hmac_secret_encrypted=None,
        last_used_at=None,
    )
    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(api_key_obj))

    async def _fake_db():
        yield db

    captured_batches = []

    async def _fake_ingest(_db, batch, *, organization_id=None, idempotency_key=None):
        captured_batches.append((batch, idempotency_key))
        inc_id = uuid.uuid4()
        outcomes = [
            IngestAlertOutcome(
                alert_id=uuid.uuid4(),
                incident_id=inc_id,
                dedup_key="prometheus:payment-5xx",
                correlation_key="default:prod:us-east-1:svc=payment-gateway",
                source=batch.source,
                outcome="created" if idx == 0 else "deduplicated",
            )
            for idx in range(len(batch.alerts))
        ]
        summary = IngestSummaryResponse(
            received=len(batch.alerts),
            source=batch.source,
            idempotent_replay=False,
            created_incidents=1,
            attached_alerts=0,
            deduplicated_alerts=len(batch.alerts) - 1,
            resolved_alerts=0,
            suppressed_alerts=0,
            noop_alerts=0,
            outcomes=outcomes,
        )
        return summary, [], 201

    monkeypatch.setattr(webhooks_mod, "ingest_normalized_batch", _fake_ingest)
    app.dependency_overrides[get_db] = _fake_db
    try:
        now_iso = datetime.now(UTC).isoformat()
        batch_payload = {
            "version": "4",
            "receiver": "intellitriage-simulator",
            "status": "firing",
            "commonLabels": {
                "env": "prod",
                "region": "us-east-1",
                "service": "payment-gateway",
            },
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": "PaymentGatewayOutage",
                        "severity": "critical",
                        "instance": "payment-gateway-01:8443",
                    },
                    "annotations": {"summary": "503 errors spiked to 34%"},
                    "startsAt": now_iso,
                }
                for _ in range(10)
            ],
        }

        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            res = await client.post(
                "/api/v1/alerts/webhook",
                headers={
                    "Authorization": f"Bearer {raw_key}",
                    "Idempotency-Key": f"sim-batch-{uuid.uuid4().hex}",
                },
                json=batch_payload,
            )

        assert res.status_code == 201
        data = res.json()
        assert data["received"] == 10
        assert data["source"] == "prometheus"
        assert data["created_incidents"] == 1
        assert data["deduplicated_alerts"] == 9
        assert len(data["outcomes"]) == 10
        assert len(captured_batches) == 1
        assert captured_batches[0][0].source == "prometheus"
        assert len(captured_batches[0][0].alerts) == 10
        assert captured_batches[0][0].alerts[0].alert_name == "PaymentGatewayOutage"
        assert api_key_obj.last_used_at is not None
    finally:
        app.dependency_overrides.clear()
