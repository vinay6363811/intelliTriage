"""Phase F unit tests for credential-bound routing, causal batch ordering & safe error logging."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import Request
from httpx import ASGITransport
from sqlalchemy.exc import OperationalError

from app.api.deps import verify_webhook_request
from app.core.config import get_settings
from app.core.exceptions import (
    ConflictError,
    DatabaseUnavailableError,
    PayloadTooLargeError,
    RateLimitError,
)
from app.core.rate_limit import rate_limiter
from app.core.security import hash_token
from app.db.session import get_db
from app.main import app
from app.models.organization import LEGACY_ORG_ID
from app.schemas.webhook import IngestSummaryResponse
from app.services import ingestion_service
from app.services.alert_adapters import NormalizedAlert, NormalizedWebhookBatch


class _ScalarResult:
    def __init__(self, value=None) -> None:
        self._value = value

    def scalar_one_or_none(self):
        return self._value


def _mock_db() -> MagicMock:
    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(None))
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    db.add = MagicMock()
    db.get_bind = MagicMock(side_effect=RuntimeError("mock"))
    return db


@pytest.mark.asyncio
async def test_phase_f_webhook_routes_ignore_spoofed_org_headers_query_and_payload(
    monkeypatch,
) -> None:
    """Webhook endpoints always use credential org_id and ignore client organization_id fields."""
    await rate_limiter.reset()
    alpha_org_id = uuid.uuid4()
    beta_org_id = uuid.uuid4()
    raw_key = "itk_live_alpha_" + uuid.uuid4().hex
    alpha_org = SimpleNamespace(id=alpha_org_id, slug="alpha-corp", status="active")
    api_key_obj = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=alpha_org_id,
        organization=alpha_org,
        key_prefix=raw_key[:12],
        key_hash=hash_token(raw_key),
        is_active=True,
        expires_at=None,
        scopes=["ingest:alerts"],
        hmac_secret_encrypted=None,
        last_used_at=None,
    )

    db = _mock_db()
    db.execute = AsyncMock(return_value=_ScalarResult(api_key_obj))

    async def _fake_db():
        yield db

    captured_orgs: list[uuid.UUID] = []

    async def _fake_ingest(_db, batch, *, organization_id=LEGACY_ORG_ID, idempotency_key=None):
        captured_orgs.append(organization_id)
        return (
            IngestSummaryResponse(
                received=len(batch.alerts),
                source=batch.source,
                created_incidents=1,
                attached_alerts=0,
                deduplicated_alerts=0,
                resolved_alerts=0,
                suppressed_alerts=0,
                noop_alerts=0,
                outcomes=[],
            ),
            [],
            201,
        )

    monkeypatch.setattr("app.api.deps.is_prometheus_enabled_for_org", AsyncMock(return_value=True))
    monkeypatch.setattr("app.api.v1.webhooks.ingest_normalized_batch", _fake_ingest)
    app.dependency_overrides[get_db] = _fake_db

    am_body = {
        "version": "4",
        "organization_id": str(beta_org_id),
        "status": "firing",
        "commonLabels": {
            "service": "checkout-api",
            "organization_id": str(beta_org_id),
        },
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "SpoofedOrgTest", "severity": "critical"},
                "annotations": {"summary": "Test"},
                "startsAt": datetime.now(UTC).isoformat(),
            }
        ],
    }

    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            for path in (
                f"/api/v1/alerts/webhook?organization_id={beta_org_id}",
                f"/api/v1/webhooks/prometheus?organization_id={beta_org_id}",
                f"/api/v1/webhooks/prometheus/alpha-corp?organization_id={beta_org_id}",
            ):
                res = await client.post(
                    path,
                    headers={
                        "Authorization": f"Bearer {raw_key}",
                        "X-Organization-Id": str(beta_org_id),
                    },
                    json=am_body,
                )
                assert res.status_code == 201, res.text
                assert res.json()["source"] == "prometheus"

        assert captured_orgs == [alpha_org_id, alpha_org_id, alpha_org_id]
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_phase_f_idempotency_conflict_and_db_failure_log_safely_without_secrets(
    monkeypatch,
) -> None:
    """409 conflicts record delivery telemetry and 503 DB logs never dump raw SQL/secrets."""
    await rate_limiter.reset()
    alpha_org_id = uuid.uuid4()
    raw_key = "itk_live_alpha_" + uuid.uuid4().hex
    alpha_org = SimpleNamespace(id=alpha_org_id, slug="alpha-corp", status="active")
    api_key_obj = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=alpha_org_id,
        organization=alpha_org,
        key_prefix=raw_key[:12],
        key_hash=hash_token(raw_key),
        is_active=True,
        expires_at=None,
        scopes=["ingest:alerts"],
        hmac_secret_encrypted=None,
        last_used_at=None,
    )
    db = _mock_db()
    db.execute = AsyncMock(return_value=_ScalarResult(api_key_obj))

    async def _fake_db():
        yield db

    recorded_events: list[dict] = []

    async def _capture_telemetry(_db, **kwargs):
        recorded_events.append(kwargs)
        return None

    async def _raise_conflict(*_args, **_kwargs):
        raise ConflictError("Idempotency-Key already used with a different alert payload")

    monkeypatch.setattr("app.api.deps.is_prometheus_enabled_for_org", AsyncMock(return_value=True))
    monkeypatch.setattr("app.api.v1.webhooks.record_webhook_delivery_event", _capture_telemetry)
    monkeypatch.setattr("app.api.v1.webhooks.ingest_normalized_batch", _raise_conflict)
    app.dependency_overrides[get_db] = _fake_db

    am_body = {
        "version": "4",
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "HighErrors", "severity": "critical"},
                "startsAt": datetime.now(UTC).isoformat(),
            }
        ],
    }

    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            res = await client.post(
                "/api/v1/webhooks/prometheus/alpha-corp",
                headers={
                    "Authorization": f"Bearer {raw_key}",
                    "Idempotency-Key": "idem-mismatch-1",
                },
                json=am_body,
            )
            assert res.status_code == 409
            assert recorded_events
            assert recorded_events[-1]["http_status"] == 409
            assert recorded_events[-1]["status"] == "rejected"
            assert recorded_events[-1]["error_code"] == "conflict"
            assert raw_key not in str(recorded_events[-1])
    finally:
        app.dependency_overrides.clear()

    # Check direct DB failure logging redacts sensitive SQL payload/params
    fail_db = _mock_db()
    secret_marker = "itk_live_SECRET_PAYLOAD_SHOULD_NOT_LOG"
    fail_db.execute = AsyncMock(
        side_effect=OperationalError("SELECT 1", {"secret": secret_marker}, RuntimeError("boom"))
    )
    logged_errors: list[dict] = []
    monkeypatch.setattr(
        ingestion_service.logger,
        "error",
        lambda event, **kw: logged_errors.append({"event": event, **kw}),
    )

    batch = NormalizedWebhookBatch(
        source="prometheus",
        alerts=[
            NormalizedAlert(
                status="firing",
                alert_name="DBDown",
                severity="critical",
                source="prometheus",
                labels={"alertname": "DBDown", "service": "api", "severity": "critical"},
                annotations={},
                generator_url=None,
                starts_at=datetime.now(UTC),
                ends_at=None,
                fingerprint=None,
                raw_payload={},
            )
        ],
    )
    with pytest.raises(DatabaseUnavailableError):
        await ingestion_service.ingest_normalized_batch(
            fail_db, batch, organization_id=alpha_org_id
        )

    assert len(logged_errors) == 1
    assert logged_errors[0]["event"] == "ingestion_database_failure"
    assert logged_errors[0]["error_type"] == "OperationalError"
    assert secret_marker not in str(logged_errors[0])


def test_phase_f_prepare_batch_orders_out_of_order_events_chronologically() -> None:
    """Within the same dedup_key, firing precedes later resolved even if serialized reversed."""
    settings = get_settings()
    t0 = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
    t1 = t0 + timedelta(minutes=4)
    labels = {
        "alertname": "ShortSpike",
        "service": "billing-api",
        "env": "prod",
        "cluster": "us-east-1",
        "severity": "warning",
    }
    batch = NormalizedWebhookBatch(
        source="prometheus",
        alerts=[
            NormalizedAlert(
                status="resolved",
                alert_name="ShortSpike",
                severity="warning",
                source="prometheus",
                labels=labels,
                annotations={},
                generator_url=None,
                starts_at=t0,
                ends_at=t1,
                fingerprint=None,
                raw_payload={},
            ),
            NormalizedAlert(
                status="firing",
                alert_name="ShortSpike",
                severity="warning",
                source="prometheus",
                labels=labels,
                annotations={},
                generator_url=None,
                starts_at=t0,
                ends_at=None,
                fingerprint=None,
                raw_payload={},
            ),
        ],
    )
    prepared = ingestion_service._prepare_batch(
        batch,
        [],
        settings.DEDUP_IGNORED_LABELS,
        settings.CORRELATION_DEFAULT_WINDOW_SECONDS,
    )
    assert [p.normalized.status for p in prepared] == ["firing", "resolved"]


@pytest.mark.asyncio
async def test_phase_f_rate_limit_and_oversized_payload_log_rejections(monkeypatch) -> None:
    """verify_webhook_request logs rejected 429 and 413 events under the key's org."""
    await rate_limiter.reset()
    settings = get_settings()
    org_id = uuid.uuid4()
    raw_key = "itk_live_rl_" + uuid.uuid4().hex
    org = SimpleNamespace(id=org_id, slug="rl-corp", status="active")
    api_key_obj = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=org_id,
        organization=org,
        key_prefix=raw_key[:12],
        key_hash=hash_token(raw_key),
        is_active=True,
        expires_at=None,
        scopes=["ingest:alerts"],
        hmac_secret_encrypted=None,
        last_used_at=None,
    )
    db = _mock_db()
    db.execute = AsyncMock(return_value=_ScalarResult(api_key_obj))

    events: list[dict] = []

    async def _capture_ev(_db, **kwargs):
        events.append(kwargs)
        return None

    monkeypatch.setattr("app.api.deps.is_prometheus_enabled_for_org", AsyncMock(return_value=True))
    monkeypatch.setattr("app.api.deps.record_webhook_delivery_event", _capture_ev)

    async def _build_request(body: bytes) -> Request:
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/webhooks/prometheus/rl-corp",
            "headers": [],
            "client": ("127.0.0.1", 50000),
        }

        async def _receive():
            return {"type": "http.request", "body": body, "more_body": False}

        return Request(scope, receive=_receive)

    creds = SimpleNamespace(scheme="Bearer", credentials=raw_key)

    # 1. Oversized body (> max bytes) -> 413 telemetry
    monkeypatch.setattr(settings, "WEBHOOK_MAX_BODY_BYTES", 10)
    req_big = await _build_request(b'{"alerts": [1, 2, 3]}')
    with pytest.raises(PayloadTooLargeError):
        await verify_webhook_request(req_big, credentials=creds, db=db)
    assert events[-1]["http_status"] == 413
    assert events[-1]["error_code"] == "payload_too_large"
    assert raw_key not in str(events[-1])

    # 2. Rate limit exceeded -> 429 telemetry
    await rate_limiter.reset()
    monkeypatch.setattr(settings, "WEBHOOK_MAX_BODY_BYTES", 2_000_000)
    monkeypatch.setattr(settings, "WEBHOOK_RATE_LIMIT_PER_MIN", 1)
    req_ok = await _build_request(b"{}")
    await verify_webhook_request(req_ok, credentials=creds, db=db)
    req_rl = await _build_request(b"{}")
    with pytest.raises(RateLimitError):
        await verify_webhook_request(req_rl, credentials=creds, db=db)
    assert events[-1]["http_status"] == 429
    assert events[-1]["error_code"] == "rate_limit_exceeded"
