"""PostgreSQL 16 integration tests verifying concurrency-safe dedup, correlation, and lifecycle."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.api.deps import get_current_user
from app.core.security import generate_api_key
from app.db.session import get_db
from app.main import app
from app.models.alert import Alert, AlertEvent
from app.models.incident import Incident, IncidentAlert
from app.models.notification import ApiKey
from app.models.service import Service, ServiceDependency
from app.models.user import User
from app.schemas.webhook import AlertmanagerAlertPayload, AlertmanagerWebhookV4
from app.services.alert_adapters import adapt_webhook_payload
from app.services.incident_service import acknowledge_incident, resolve_incident
from app.services.ingestion_service import ingest_alertmanager_webhook, ingest_normalized_batch


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_scenarios_1_through_5_end_to_end(pg_db) -> None:
    svc_pg = Service(slug="postgres-primary", name="Postgres Primary", default_severity="P1")
    svc_checkout = Service(slug="checkout-api", name="Checkout API", default_severity="P1")
    svc_media = Service(slug="media-transcoder", name="Media Transcoder", default_severity="P3")
    svc_search = Service(slug="search-indexer", name="Search Indexer", default_severity="P3")
    pg_db.add_all([svc_pg, svc_checkout, svc_media, svc_search])
    await pg_db.flush()
    pg_db.add(
        ServiceDependency(
            service_id=svc_checkout.id,
            depends_on_service_id=svc_pg.id,
            dependency_type="hard",
        )
    )
    await pg_db.commit()

    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    # Scenario 1 & 2: CPU + Memory on postgres-primary + API latency on dependent checkout-api
    for _ in range(3):
        b = adapt_webhook_payload(
            {
                "alert_name": "PostgresHighCPU",
                "severity": "high",
                "service": "postgres-primary",
                "env": "prod",
                "cluster": "us-east-1",
                "starts_at": t0.isoformat(),
            }
        )
        await ingest_normalized_batch(pg_db, b)

    b_lat = adapt_webhook_payload(
        {
            "alert_name": "CheckoutAPILatency",
            "severity": "critical",
            "service": "checkout-api",
            "env": "prod",
            "cluster": "us-east-1",
            "starts_at": (t0 + timedelta(seconds=30)).isoformat(),
        }
    )
    await ingest_normalized_batch(pg_db, b_lat)

    # Scenario 3: Unrelated service at same timestamp creates separate incident
    b_media = adapt_webhook_payload(
        {
            "alert_name": "MediaBacklog",
            "severity": "warning",
            "service": "media-transcoder",
            "env": "prod",
            "cluster": "us-east-1",
            "starts_at": (t0 + timedelta(seconds=31)).isoformat(),
        }
    )
    await ingest_normalized_batch(pg_db, b_media)

    # Scenario 4: Later alert on checkout-api 60 minutes later (>1800s) creates separate incident
    b_later = adapt_webhook_payload(
        {
            "alert_name": "CheckoutMemorySpike",
            "severity": "high",
            "service": "checkout-api",
            "env": "prod",
            "cluster": "us-east-1",
            "starts_at": (t0 + timedelta(minutes=60)).isoformat(),
        }
    )
    await ingest_normalized_batch(pg_db, b_later)

    incidents = list((await pg_db.execute(select(Incident))).scalars().all())
    assert len(incidents) == 3
    links = list((await pg_db.execute(select(IncidentAlert))).scalars().all())
    assert any("service_dependency" in link.correlation_reason for link in links)
    events_count = (await pg_db.execute(select(func.count(AlertEvent.id)))).scalar_one()
    assert events_count == 6


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_webhook_idempotency_and_alert_retrieval(pg_db) -> None:
    plaintext_key, prefix, key_hash = generate_api_key()
    pg_db.add(
        ApiKey(
            name="Test Webhook Key",
            key_prefix=prefix,
            key_hash=key_hash,
            scopes=["ingest:alerts"],
            is_active=True,
        )
    )
    user = User(
        email="reader@example.com",
        full_name="Alert Reader",
        password_hash="hashed",
        role="viewer",
    )
    pg_db.add(user)
    await pg_db.commit()

    async def _override_db():
        yield pg_db

    from app.api.deps import get_current_user

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            payload = {
                "version": "4",
                "status": "firing",
                "commonLabels": {"env": "prod", "service": "checkout-api"},
                "alerts": [
                    {
                        "status": "firing",
                        "labels": {"alertname": "Checkout5xxSpike", "severity": "critical"},
                        "annotations": {"summary": "Checkout 5xx > 5%"},
                        "startsAt": datetime.now(UTC).isoformat(),
                    }
                ],
            }
            headers = {
                "Authorization": f"Bearer {plaintext_key}",
                "Idempotency-Key": "idem-key-001",
            }
            first = await client.post("/api/v1/alerts/webhook", json=payload, headers=headers)
            assert first.status_code == 201
            assert first.json()["created_incidents"] == 1
            alert_id = first.json()["outcomes"][0]["alert_id"]

            # Repeated HTTP retry with same Idempotency-Key -> 200 replay
            replay = await client.post("/api/v1/alerts/webhook", json=payload, headers=headers)
            assert replay.status_code == 200
            assert replay.json()["idempotent_replay"] is True

            # Reusing same Idempotency-Key with different payload -> 409 Conflict
            conflict = await client.post(
                "/api/v1/alerts/webhook",
                json={"alert_name": "DifferentAlert", "severity": "warning"},
                headers=headers,
            )
            assert conflict.status_code == 409

            # Repeated alert without Idempotency-Key -> deduplicates in place
            repeat_dedup = await client.post(
                "/api/v1/alerts/webhook",
                json=payload,
                headers={"Authorization": f"Bearer {plaintext_key}"},
            )
            assert repeat_dedup.status_code == 200
            assert repeat_dedup.json()["deduplicated_alerts"] == 1

            # Retrieve via GET /api/v1/alerts and GET /api/v1/alerts/{id}
            listed = await client.get("/api/v1/alerts?source=prometheus")
            assert listed.status_code == 200
            assert listed.json()["total"] == 1
            assert listed.json()["items"][0]["occurrence_count"] == 2

            fetched = await client.get(f"/api/v1/alerts/{alert_id}")
            assert fetched.status_code == 200
            assert fetched.json()["alert_name"] == "Checkout5xxSpike"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_foundation_db_roundtrip_endpoint(pg_db) -> None:
    admin = User(
        email="pg-admin@intellitriage.local",
        password_hash="x",
        full_name="PG Admin",
        role="admin",
        is_active=True,
    )
    pg_db.add(admin)
    await pg_db.commit()
    await pg_db.refresh(admin)

    async def _override_db():
        yield pg_db

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: admin
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post("/health/db-test")
            assert res.status_code == 200
            data = res.json()
            assert data["status"] == "ok"
            assert data["database"] == "connected"
            assert data["record_id"] is not None
            assert data["total_records"] >= 1
    finally:
        app.dependency_overrides.clear()


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_concurrent_duplicate_burst_creates_single_incident(pg_db) -> None:
    now = datetime.now(UTC)

    def make_webhook(replica: str) -> AlertmanagerWebhookV4:
        return AlertmanagerWebhookV4(
            alerts=[
                AlertmanagerAlertPayload(
                    status="firing",
                    labels={
                        "alertname": "Checkout5xxHigh",
                        "service": "checkout-api",
                        "env": "prod",
                        "cluster": "us-east-1",
                        "severity": "warning",
                        "prometheus_replica": replica,
                    },
                    annotations={"summary": "Elevated 5xx errors"},
                    startsAt=now,
                )
            ]
        )

    # Sequential burst inside same DB session validates dedup + correlation
    for idx in range(5):
        await ingest_alertmanager_webhook(pg_db, make_webhook(f"prom-{idx}"))

    # Attach a distinct critical alert for the same service -> should correlate & escalate to P1
    await ingest_alertmanager_webhook(
        pg_db,
        AlertmanagerWebhookV4(
            alerts=[
                AlertmanagerAlertPayload(
                    status="firing",
                    labels={
                        "alertname": "CheckoutDBPoolExhausted",
                        "service": "checkout-api",
                        "env": "prod",
                        "cluster": "us-east-1",
                        "severity": "critical",
                    },
                    annotations={"summary": "DB connections saturated"},
                    startsAt=now,
                )
            ]
        ),
    )

    incidents = list((await pg_db.execute(select(Incident))).scalars().all())
    alerts = list((await pg_db.execute(select(Alert))).scalars().all())
    assert len(incidents) == 1
    assert incidents[0].severity == "P1"
    assert incidents[0].firing_alert_count == 2
    assert len(alerts) == 2

    first_alert_hits = next(a.occurrence_count for a in alerts if a.alert_name == "Checkout5xxHigh")
    assert first_alert_hits == 5

    # Lifecycle check
    actor = User(
        email="sre@example.com",
        full_name="OnCall SRE",
        password_hash="hashed",
        role="responder",
    )
    pg_db.add(actor)
    await pg_db.commit()

    acked = await acknowledge_incident(
        pg_db, incident_id=incidents[0].id, actor=actor, note="Investigating", actor_ip="127.0.0.1"
    )
    assert acked.status == "acknowledged"

    resolved = await resolve_incident(
        pg_db,
        incident_id=incidents[0].id,
        actor=actor,
        resolution_note="Fixed pool",
        actor_ip="127.0.0.1",
    )
    assert resolved.status == "resolved"
    total_open = (
        await pg_db.execute(
            select(func.count(Incident.id)).where(Incident.status != "resolved")
        )
    ).scalar_one()
    assert total_open == 0
    await asyncio.sleep(0)


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_phase3_multi_alert_and_transaction_rollback(
    pg_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify multi-alert Alertmanager + generic persistence and clean rollback on DB failure."""
    from sqlalchemy.exc import OperationalError

    from app.api.v1 import webhooks as webhooks_mod
    from app.core.exceptions import DatabaseUnavailableError
    from app.models.alert import WebhookDelivery

    async def _noop_bg(_candidates):
        return None

    monkeypatch.setattr(webhooks_mod, "_dispatch_push_background", _noop_bg)

    plaintext_key, prefix, key_hash = generate_api_key()
    pg_db.add(
        ApiKey(
            name="Phase 3 PG Key",
            key_prefix=prefix,
            key_hash=key_hash,
            scopes=["ingest:alerts"],
            is_active=True,
        )
    )
    await pg_db.commit()

    async def _override_db():
        yield pg_db

    app.dependency_overrides[get_db] = _override_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            now_iso = datetime.now(UTC).isoformat()
            # 1. Persist multi-alert Prometheus v4 batch via HTTP endpoint
            prom_res = await client.post(
                "/api/v1/alerts/webhook",
                headers={
                    "Authorization": f"Bearer {plaintext_key}",
                    "Idempotency-Key": "pg-multi-001",
                },
                json={
                    "version": "4",
                    "status": "firing",
                    "commonLabels": {"env": "prod", "service": "checkout-api"},
                    "alerts": [
                        {
                            "status": "firing",
                            "labels": {
                                "alertname": "MultiAlertOne",
                                "severity": "critical",
                                "instance": "pod-1",
                            },
                            "annotations": {"summary": "First multi alert"},
                            "startsAt": now_iso,
                            "endsAt": "0001-01-01T00:00:00Z",
                        },
                        {
                            "status": "firing",
                            "labels": {
                                "alertname": "MultiAlertTwo",
                                "severity": "warning",
                                "instance": "pod-2",
                            },
                            "annotations": {"summary": "Second multi alert"},
                            "startsAt": now_iso,
                        },
                    ],
                },
            )
            assert prom_res.status_code == 201
            prom_body = prom_res.json()
            assert prom_body["success"] is True
            assert prom_body["accepted_count"] == 2
            assert prom_body["persisted_count"] == 2

            # 2. Persist generic JSON alert via HTTP endpoint
            gen_res = await client.post(
                "/api/v1/alerts/webhook",
                headers={"Authorization": f"Bearer {plaintext_key}"},
                json={
                    "alert_name": "GenericDiskPressure",
                    "severity": "high",
                    "source": "custom-agent",
                    "service": "worker-node",
                    "summary": "Disk > 90%",
                    "starts_at": now_iso,
                },
            )
            assert gen_res.status_code == 201
            assert gen_res.json()["persisted_count"] == 1

            before_alert_count = (await pg_db.execute(select(func.count(Alert.id)))).scalar_one()
            assert before_alert_count == 3

            # 3. Induce mid-transaction DB commit failure -> rollback leaves zero orphans
            async def _failing_commit():
                raise OperationalError("COMMIT", {}, Exception("simulated disk full"))

            monkeypatch.setattr(pg_db, "commit", _failing_commit)
            failing_batch = adapt_webhook_payload(
                {
                    "alert_name": "RollbackCheckAlert",
                    "severity": "critical",
                    "source": "custom",
                    "starts_at": now_iso,
                }
            )
            with pytest.raises(DatabaseUnavailableError):
                await ingest_normalized_batch(
                    pg_db,
                    failing_batch,
                    idempotency_key="pg-rollback-001",
                )
            monkeypatch.undo()

            after_alert_count = (await pg_db.execute(select(func.count(Alert.id)))).scalar_one()
            idem_rows = (
                await pg_db.execute(
                    select(func.count(WebhookDelivery.id)).where(
                        WebhookDelivery.idempotency_key == "pg-rollback-001"
                    )
                )
            ).scalar_one()
            assert after_alert_count == 3
            assert idem_rows == 0
    finally:
        app.dependency_overrides.clear()


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_real_concurrent_duplicate_and_correlation_safety(
    pg_session_factory,
) -> None:
    """Run true parallel Postgres transactions to verify advisory locks prevent duplicate races."""
    t0 = datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC)

    async with pg_session_factory() as setup_db:
        svc_pg = Service(slug="postgres-primary", name="Postgres Primary", default_severity="P1")
        svc_checkout = Service(slug="checkout-api", name="Checkout API", default_severity="P1")
        setup_db.add_all([svc_pg, svc_checkout])
        await setup_db.flush()
        setup_db.add(
            ServiceDependency(
                service_id=svc_checkout.id,
                depends_on_service_id=svc_pg.id,
                dependency_type="hard",
            )
        )
        await setup_db.commit()

    async def _ingest_one(payload: dict) -> None:
        async with pg_session_factory() as session:
            batch = adapt_webhook_payload(payload)
            await ingest_normalized_batch(session, batch)

    # Launch concurrent duplicates (with replica/severity aliases) + same-service + dep-service
    severity_aliases = ["error", "high", "P2", "error"]
    tasks = [
        _ingest_one(
            {
                "version": "4",
                "alerts": [
                    {
                        "status": "firing",
                        "labels": {
                            "alertname": "CheckoutErrorBurst",
                            "service": "checkout-api",
                            "env": "prod",
                            "cluster": "us-east-1",
                            "severity": sev,
                            "prometheus_replica": f"prom-{idx}",
                            "replica": f"rep-{idx % 2}",
                        },
                        "startsAt": (t0 + timedelta(seconds=idx * 5)).isoformat(),
                    }
                ],
            }
        )
        for idx, sev in enumerate(severity_aliases)
    ]
    tasks.append(
        _ingest_one(
            {
                "alert_name": "CheckoutMemoryOOM",
                "severity": "crit",
                "source": "prometheus",
                "service": "checkout-api",
                "env": "prod",
                "cluster": "us-east-1",
                "starts_at": (t0 + timedelta(seconds=2)).isoformat(),
            }
        )
    )
    tasks.append(
        _ingest_one(
            {
                "alert_name": "PostgresPoolExhausted",
                "severity": "high",
                "source": "prometheus",
                "service": "postgres-primary",
                "env": "prod",
                "cluster": "us-east-1",
                "starts_at": (t0 + timedelta(seconds=3)).isoformat(),
            }
        )
    )

    await asyncio.gather(*tasks)

    # Low-severity alert arriving later must attach without downgrading P1 incident
    await _ingest_one(
        {
            "alert_name": "CheckoutMinorNotice",
            "severity": "low",
            "source": "prometheus",
            "service": "checkout-api",
            "env": "prod",
            "cluster": "us-east-1",
            "starts_at": (t0 + timedelta(seconds=60)).isoformat(),
        }
    )

    async with pg_session_factory() as verify_db:
        incidents = list((await verify_db.execute(select(Incident))).scalars().all())
        alerts = list((await verify_db.execute(select(Alert))).scalars().all())
        assert len(incidents) == 1
        assert incidents[0].severity == "P1"
        assert incidents[0].alert_count == 4
        assert incidents[0].firing_alert_count == 4
        assert len(alerts) == 4
        burst = next(a for a in alerts if a.alert_name == "CheckoutErrorBurst")
        assert burst.occurrence_count == 4
        assert burst.severity == "high"


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_out_of_order_and_resolved_then_refired_lifecycle(pg_db) -> None:
    """Verify out-of-order first_seen adjustments, resolved endsAt handling, & safe re-firing."""
    t0 = datetime(2026, 12, 10, 16, 0, 0, tzinfo=UTC)

    # 1. Later alert arrives first at T+10m
    await ingest_normalized_batch(
        pg_db,
        adapt_webhook_payload(
            {
                "alert_name": "OrderApiSlow",
                "severity": "warn",
                "source": "prometheus",
                "service": "orders-api",
                "env": "prod",
                "cluster": "us-east-1",
                "starts_at": (t0 + timedelta(minutes=10)).isoformat(),
            }
        ),
    )

    # 2. Delayed earlier repeat arrives at T+2m -> updates first_seen_at without moving last_seen
    await ingest_normalized_batch(
        pg_db,
        adapt_webhook_payload(
            {
                "alert_name": "OrderApiSlow",
                "severity": "warning",
                "source": "Prometheus",
                "service": "orders-api",
                "env": "prod",
                "cluster": "us-east-1",
                "starts_at": (t0 + timedelta(minutes=2)).isoformat(),
            }
        ),
    )

    alerts = list((await pg_db.execute(select(Alert))).scalars().all())
    incidents = list((await pg_db.execute(select(Incident))).scalars().all())
    assert len(alerts) == 1
    assert alerts[0].occurrence_count == 2
    assert alerts[0].first_seen_at == t0 + timedelta(minutes=2)
    assert alerts[0].last_seen_at == t0 + timedelta(minutes=10)
    assert len(incidents) == 1
    assert incidents[0].first_triggered_at == t0 + timedelta(minutes=2)
    assert incidents[0].severity == "P3"

    # 3. Correlated out-of-order higher-severity alert at T+5m -> escalates P3 -> P2
    await ingest_normalized_batch(
        pg_db,
        adapt_webhook_payload(
            {
                "alert_name": "OrderApiErrors",
                "severity": "error",
                "source": "prometheus",
                "service": "orders-api",
                "env": "prod",
                "cluster": "us-east-1",
                "starts_at": (t0 + timedelta(minutes=5)).isoformat(),
            }
        ),
    )
    await pg_db.refresh(incidents[0])
    assert incidents[0].alert_count == 2
    assert incidents[0].severity == "P2"

    # 4. Prometheus resolved webhook carries original startsAt=T+2m & endsAt=T+15m
    await ingest_normalized_batch(
        pg_db,
        adapt_webhook_payload(
            {
                "version": "4",
                "status": "resolved",
                "commonLabels": {
                    "service": "orders-api",
                    "env": "prod",
                    "cluster": "us-east-1",
                },
                "alerts": [
                    {
                        "status": "resolved",
                        "labels": {"alertname": "OrderApiSlow", "severity": "warning"},
                        "startsAt": (t0 + timedelta(minutes=2)).isoformat(),
                        "endsAt": (t0 + timedelta(minutes=15)).isoformat(),
                    }
                ],
            }
        ),
    )
    resolved_first = (
        await pg_db.execute(select(Alert).where(Alert.alert_name == "OrderApiSlow"))
    ).scalar_one()
    assert resolved_first.status == "resolved"
    assert resolved_first.last_seen_at == t0 + timedelta(minutes=15)

    # 5. New firing alert after resolve creates a new firing row (is_flapping=True within 5m)
    await ingest_normalized_batch(
        pg_db,
        adapt_webhook_payload(
            {
                "alert_name": "OrderApiSlow",
                "severity": "warning",
                "source": "prometheus",
                "service": "orders-api",
                "env": "prod",
                "cluster": "us-east-1",
                "starts_at": (t0 + timedelta(minutes=18)).isoformat(),
            }
        ),
    )
    slow_rows = list(
        (
            await pg_db.execute(
                select(Alert)
                .where(Alert.alert_name == "OrderApiSlow")
                .order_by(Alert.first_seen_at)
            )
        )
        .scalars()
        .all()
    )
    assert len(slow_rows) == 2
    assert slow_rows[0].status == "resolved"
    assert slow_rows[1].status == "firing"
    assert slow_rows[1].is_flapping is True
    assert slow_rows[1].occurrence_count == 1


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_phase5_operational_analytics_and_filters(pg_db) -> None:
    """Verify Phase 5 analytics summary (P1..P4, active alerts, trends, health) & filters."""
    svc_checkout = Service(slug="checkout-api", name="Checkout API", default_severity="P1")
    svc_media = Service(slug="media-worker", name="Media Worker", default_severity="P3")
    pg_db.add_all([svc_checkout, svc_media])
    responder = User(
        email="ops@intellitriage.local",
        full_name="Ops Responder",
        password_hash="hashed",
        role="responder",
        is_active=True,
    )
    viewer = User(
        email="viewer@intellitriage.local",
        full_name="ReadOnly Viewer",
        password_hash="hashed",
        role="viewer",
        is_active=True,
    )
    pg_db.add_all([responder, viewer])
    await pg_db.commit()
    await pg_db.refresh(svc_checkout)
    await pg_db.refresh(svc_media)

    now = datetime.now(UTC)
    # P1 active incident on checkout-api (with 2 occurrences -> 1 duplicate)
    for idx in range(2):
        await ingest_normalized_batch(
            pg_db,
            adapt_webhook_payload(
                {
                    "alert_name": "Checkout5xxSurge",
                    "severity": "critical",
                    "source": "prometheus",
                    "service": "checkout-api",
                    "env": "prod",
                    "cluster": "us-east-1",
                    "starts_at": (now - timedelta(minutes=20 - idx)).isoformat(),
                }
            ),
        )
    # P3 active incident on media-worker in staging
    await ingest_normalized_batch(
        pg_db,
        adapt_webhook_payload(
            {
                "alert_name": "MediaQueueBacklog",
                "severity": "warning",
                "source": "prometheus",
                "service": "media-worker",
                "env": "staging",
                "cluster": "eu-west-1",
                "starts_at": (now - timedelta(minutes=10)).isoformat(),
            }
        ),
    )

    async def _override_db():
        yield pg_db

    current_actor = responder
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: current_actor
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            summary_res = await client.get("/api/v1/analytics/summary?window_hours=24")
            assert summary_res.status_code == 200
            summary = summary_res.json()
            assert summary["open_incidents"] == 2
            assert summary["critical_incidents"] == 1
            assert summary["warning_incidents"] == 1
            assert summary["info_incidents"] == 0
            assert summary["active_alerts"] == 2
            assert summary["total_alerts"] == 3
            assert summary["duplicate_alerts"] == 1
            assert len(summary["incident_trends"]) >= 1

            checkout_health = next(
                s for s in summary["service_health"] if s["slug"] == "checkout-api"
            )
            assert checkout_health["highest_severity"] == "P1"
            assert "prod" in checkout_health["environments"]
            assert checkout_health["health_status"] == "critical"

            # Incident queue filter by service_id and env + enriched service metadata
            inc_res = await client.get(
                f"/api/v1/incidents?service_id={svc_checkout.id}&env=prod&sort_by=updated_at"
            )
            assert inc_res.status_code == 200
            inc_body = inc_res.json()
            assert inc_body["total"] == 1
            inc_item = inc_body["items"][0]
            assert inc_item["service_name"] == "Checkout API"
            assert inc_item["environment"] == "prod"

            det_res = await client.get(f"/api/v1/incidents/{inc_item['id']}")
            assert det_res.status_code == 200
            assert "checkout-api" in det_res.json()["affected_services"]

            # Alert filter by service and env
            al_res = await client.get("/api/v1/alerts?service=media-worker&env=staging")
            assert al_res.status_code == 200
            assert al_res.json()["total"] == 1
            assert al_res.json()["items"][0]["alert_name"] == "MediaQueueBacklog"

            # Role permission enforcement: viewer rejected on acknowledge/resolve
            current_actor = viewer
            forbidden = await client.post(f"/api/v1/incidents/{inc_item['id']}/acknowledge")
            assert forbidden.status_code == 403
    finally:
        app.dependency_overrides.clear()
