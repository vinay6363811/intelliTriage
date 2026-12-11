"""Tests for POST /api/v1/alerts/webhook: adapters, validation, auth, retries & DB failures."""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from app.api.deps import verify_webhook_request
from app.db.session import get_db
from app.main import app
from app.schemas.webhook import IngestAlertOutcome, IngestSummaryResponse
from app.services.alert_adapters import adapt_webhook_payload


def test_prometheus_alertmanager_adapter_normalizes_fields() -> None:
    now = datetime.now(UTC).isoformat()
    payload = {
        "version": "4",
        "status": "firing",
        "receiver": "intellitriage-webhook",
        "commonLabels": {"env": "prod", "service": "checkout-api"},
        "commonAnnotations": {"runbook_url": "https://runbooks.internal/checkout"},
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "Checkout5xxHigh", "severity": "page"},
                "annotations": {"summary": "5xx spike"},
                "startsAt": now,
            }
        ],
    }
    batch = adapt_webhook_payload(payload)
    assert batch.source == "prometheus"
    assert len(batch.alerts) == 1
    alert = batch.alerts[0]
    assert alert.alert_name == "Checkout5xxHigh"
    assert alert.severity == "critical"
    assert alert.labels["env"] == "prod"
    assert alert.annotations["runbook_url"] == "https://runbooks.internal/checkout"


def test_generic_alert_adapter_normalizes_fields_and_blocks_xss_runbook() -> None:
    payload = {
        "alert_name": "QueueBacklogHigh",
        "status": "ok",
        "severity": "p2",
        "source": "grafana",
        "service": "payments-worker",
        "runbook_url": "javascript:alert(1)",
        "starts_at": datetime.now(UTC).isoformat(),
    }
    batch = adapt_webhook_payload(payload)
    assert batch.source == "grafana"
    assert batch.alerts[0].status == "resolved"
    assert batch.alerts[0].severity == "high"
    assert "runbook_url" not in batch.alerts[0].annotations


@pytest.mark.asyncio
async def test_webhook_rejects_invalid_json_missing_fields_and_bad_timestamps() -> None:
    async def _fake_db():
        yield AsyncMock()

    # Use direct raw body forwarding for auth-bypassed validation tests
    from fastapi import Request

    async def _raw_body(request: Request) -> bytes:
        return await request.body()

    app.dependency_overrides[verify_webhook_request] = _raw_body
    app.dependency_overrides[get_db] = _fake_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Invalid JSON -> 400
            bad_json = await client.post(
                "/api/v1/alerts/webhook",
                content=b"{broken json",
                headers={"Content-Type": "application/json"},
            )
            assert bad_json.status_code == 400
            assert bad_json.json()["code"] == "invalid_json"

            # 2. Empty body -> 400
            empty = await client.post("/api/v1/alerts/webhook", content=b"   ")
            assert empty.status_code == 400

            # 3. Missing required alert_name -> 422
            missing_field = await client.post("/api/v1/alerts/webhook", json={"severity": "high"})
            assert missing_field.status_code == 422
            assert missing_field.json()["code"] == "validation_error"

            # 4. Prometheus alert missing alertname -> 422
            prom_missing = await client.post(
                "/api/v1/alerts/webhook",
                json={"version": "4", "alerts": [{"status": "firing", "labels": {"env": "prod"}}]},
            )
            assert prom_missing.status_code == 422

            # 5. Invalid severity -> 422
            bad_sev = await client.post(
                "/api/v1/alerts/webhook",
                json={"alert_name": "TestAlert", "severity": "catastrophic_banana"},
            )
            assert bad_sev.status_code == 422

            # 6. Invalid timestamp string -> 422
            bad_ts = await client.post(
                "/api/v1/alerts/webhook",
                json={"alert_name": "TestAlert", "starts_at": "not-a-timestamp"},
            )
            assert bad_ts.status_code == 422

            # 7. ends_at before starts_at -> 422
            now = datetime.now(UTC)
            inverted_ts = await client.post(
                "/api/v1/alerts/webhook",
                json={
                    "alert_name": "TestAlert",
                    "starts_at": now.isoformat(),
                    "ends_at": (now - timedelta(minutes=5)).isoformat(),
                },
            )
            assert inverted_ts.status_code == 422
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_webhook_returns_503_when_database_fails() -> None:
    from fastapi import Request

    async def _raw_body(request: Request) -> bytes:
        return await request.body()

    failing_db = AsyncMock()
    failing_db.execute.side_effect = OperationalError("SELECT 1", {}, Exception("db down"))

    async def _override_db():
        yield failing_db

    app.dependency_overrides[verify_webhook_request] = _raw_body
    app.dependency_overrides[get_db] = _override_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post(
                "/api/v1/alerts/webhook",
                json={
                    "alert_name": "CheckoutLatencyHigh",
                    "severity": "critical",
                    "source": "prometheus",
                },
            )
            assert res.status_code == 503
            body = res.json()
            assert body["code"] == "database_unavailable"
            assert "request_id" in body
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_webhook_valid_payload_returns_201_with_mocked_ingestion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import Request

    from app.api.v1 import webhooks as webhooks_mod

    async def _raw_body(request: Request) -> bytes:
        return await request.body()

    async def _fake_db():
        yield AsyncMock()

    mock_summary = IngestSummaryResponse(
        received=1,
        source="prometheus",
        idempotent_replay=False,
        created_incidents=1,
        attached_alerts=0,
        deduplicated_alerts=0,
        resolved_alerts=0,
        suppressed_alerts=0,
        noop_alerts=0,
        outcomes=[
            IngestAlertOutcome(
                alert_id=uuid.uuid4(),
                incident_id=uuid.uuid4(),
                dedup_key="prometheus:abc",
                correlation_key="default:prod:us-east-1:svc=checkout-api",
                source="prometheus",
                outcome="created",
            )
        ],
    )

    async def _fake_ingest(_db, _batch, *, organization_id=None, idempotency_key=None):
        assert idempotency_key == "req-123"
        return mock_summary, [], 201

    monkeypatch.setattr(webhooks_mod, "ingest_normalized_batch", _fake_ingest)
    app.dependency_overrides[verify_webhook_request] = _raw_body
    app.dependency_overrides[get_db] = _fake_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post(
                "/api/v1/alerts/webhook",
                headers={"Idempotency-Key": "req-123"},
                json={
                    "version": "4",
                    "alerts": [
                        {
                            "status": "firing",
                            "labels": {"alertname": "Checkout5xxHigh", "severity": "critical"},
                        }
                    ],
                },
            )
            assert res.status_code == 201
            assert res.json()["created_incidents"] == 1
            assert res.json()["source"] == "prometheus"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_webhook_requires_auth_header_by_default() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post(
            "/api/v1/alerts/webhook",
            json={"alert_name": "UnauthorizedTest", "severity": "warning"},
        )
        assert res.status_code == 401
        assert res.json()["code"] == "unauthorized"


@pytest.mark.asyncio
async def test_webhook_rejects_invalid_bearer_token() -> None:
    from unittest.mock import MagicMock

    class _NoneResult:
        def scalar_one_or_none(self):
            return None

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(return_value=_NoneResult())

    async def _fake_db():
        yield fake_db

    app.dependency_overrides[get_db] = _fake_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            bad_token = "itk_live_invalid_secret_never_leaked"
            res = await client.post(
                "/api/v1/alerts/webhook",
                headers={"Authorization": f"Bearer {bad_token}"},
                json={"alert_name": "InvalidKeyTest", "severity": "warning"},
            )
            assert res.status_code == 401
            assert res.json()["code"] == "unauthorized"
            assert bad_token not in res.text
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_webhook_multiple_prometheus_alerts_and_zero_sentinel_ends_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import Request

    from app.api.v1 import webhooks as webhooks_mod

    captured_batches = []

    async def _raw_body(request: Request) -> bytes:
        return await request.body()

    async def _fake_db():
        yield AsyncMock()

    async def _fake_ingest(_db, batch, *, organization_id=None, idempotency_key=None):
        captured_batches.append(batch)
        summary = IngestSummaryResponse(
            success=True,
            received=len(batch.alerts),
            accepted_count=len(batch.alerts),
            persisted_count=len(batch.alerts),
            source=batch.source,
            idempotent_replay=False,
            created_incidents=1,
            attached_alerts=len(batch.alerts) - 1,
            deduplicated_alerts=0,
            resolved_alerts=0,
            suppressed_alerts=0,
            noop_alerts=0,
            outcomes=[
                IngestAlertOutcome(
                    alert_id=uuid.uuid4(),
                    incident_id=uuid.uuid4(),
                    dedup_key=f"{batch.source}:{i}",
                    correlation_key="default:prod:us-east-1:svc=checkout-api",
                    source=batch.source,
                    outcome="created" if i == 0 else "attached",
                )
                for i in range(len(batch.alerts))
            ],
        )
        return summary, [], 201

    monkeypatch.setattr(webhooks_mod, "ingest_normalized_batch", _fake_ingest)
    app.dependency_overrides[verify_webhook_request] = _raw_body
    app.dependency_overrides[get_db] = _fake_db
    try:
        now_iso = datetime.now(UTC).isoformat()
        payload = {
            "version": "4",
            "status": "firing",
            "receiver": "intellitriage-webhook",
            "commonLabels": {"env": "prod", "cluster": "us-east-1", "service": "checkout-api"},
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": "Checkout5xxHigh",
                        "severity": "page",
                        "instance": "pod-1:8080",
                    },
                    "annotations": {"summary": "Checkout 5xx error spike"},
                    "startsAt": now_iso,
                    "endsAt": "0001-01-01T00:00:00Z",
                },
                {
                    "status": "firing",
                    "labels": {
                        "alertname": "CheckoutLatencyHigh",
                        "severity": "error",
                        "instance": "pod-2:8080",
                    },
                    "annotations": {"summary": "Checkout p99 > 1800ms"},
                    "startsAt": now_iso,
                },
            ],
        }

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post(
                "/api/v1/alerts/webhook",
                headers={"X-Alert-Source": "Prometheus"},
                json=payload,
            )

        assert res.status_code == 201
        body = res.json()
        assert body["success"] is True
        assert body["accepted_count"] == 2
        assert body["persisted_count"] == 2
        assert body["ingestion_id"]
        assert body["received_at"]
        assert len(captured_batches) == 1
        assert captured_batches[0].source == "prometheus"
        assert captured_batches[0].alerts[0].severity == "critical"
        assert captured_batches[0].alerts[0].ends_at is None
        assert captured_batches[0].alerts[1].severity == "high"
    finally:
        app.dependency_overrides.clear()
