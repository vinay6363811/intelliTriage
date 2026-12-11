"""Phase B PostgreSQL integration tests for multi-tenant DB constraints, isolation & events."""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from app.core.config import get_settings
from app.core.event_bus import event_bus
from app.core.rate_limit import rate_limiter
from app.core.security import generate_api_key, hash_password
from app.core.ws_manager import WebSocketManager
from app.db.session import get_db
from app.main import app
from app.models.alert import Alert
from app.models.incident import CorrelationRule
from app.models.notification import ApiKey
from app.models.organization import Organization, OrganizationMembership
from app.models.service import Service
from app.models.user import Team, User
from app.services import notification_service
from app.services.alert_adapters import adapt_webhook_payload
from app.services.ingestion_service import ingest_normalized_batch
from app.services.notification_service import dispatch_push_for_incident


class _FakeWS:
    def __init__(self) -> None:
        self.sent_texts: list[str] = []

    async def accept(self) -> None:
        return None

    async def send_json(self, data: dict) -> None:
        self.sent_texts.append(json.dumps(data))

    async def send_text(self, text: str) -> None:
        self.sent_texts.append(text)


async def _setup_two_orgs(pg_db):
    """Create two completely independent organizations, admins, engineers, viewer, and API keys."""
    org_a = Organization(
        id=uuid.uuid4(),
        name="Acme Corp",
        slug="acme-corp",
        status="active",
        is_default=False,
    )
    org_b = Organization(
        id=uuid.uuid4(),
        name="Beta Systems",
        slug="beta-systems",
        status="active",
        is_default=False,
    )
    pg_db.add_all([org_a, org_b])
    await pg_db.flush()

    pw = "MultiTenant123!Pass"
    alice_admin = User(
        email="alice.admin@acme.test",
        full_name="Alice Admin",
        password_hash=hash_password(pw),
        role="admin",
        default_organization_id=org_a.id,
        is_active=True,
    )
    alice_eng = User(
        email="alice.eng@acme.test",
        full_name="Alice Engineer",
        password_hash=hash_password(pw),
        role="responder",
        default_organization_id=org_a.id,
        is_active=True,
    )
    bob_admin = User(
        email="bob.admin@beta.test",
        full_name="Bob Admin",
        password_hash=hash_password(pw),
        role="admin",
        default_organization_id=org_b.id,
        is_active=True,
    )
    bob_viewer = User(
        email="bob.viewer@beta.test",
        full_name="Bob Viewer",
        password_hash=hash_password(pw),
        role="viewer",
        default_organization_id=org_b.id,
        is_active=True,
    )
    pg_db.add_all([alice_admin, alice_eng, bob_admin, bob_viewer])
    await pg_db.flush()

    pg_db.add_all(
        [
            OrganizationMembership(
                organization_id=org_a.id,
                user_id=alice_admin.id,
                role="org_admin",
                is_active=True,
            ),
            OrganizationMembership(
                organization_id=org_a.id,
                user_id=alice_eng.id,
                role="engineer",
                is_active=True,
            ),
            OrganizationMembership(
                organization_id=org_b.id,
                user_id=bob_admin.id,
                role="org_admin",
                is_active=True,
            ),
            OrganizationMembership(
                organization_id=org_b.id,
                user_id=bob_viewer.id,
                role="viewer",
                is_active=True,
            ),
        ]
    )

    raw_a, prefix_a, hash_a = generate_api_key()
    raw_b, prefix_b, hash_b = generate_api_key()
    key_a = ApiKey(
        organization_id=org_a.id,
        name="Acme Prometheus",
        key_prefix=prefix_a,
        key_hash=hash_a,
        scopes=["ingest:alerts"],
        created_by=alice_admin.id,
        is_active=True,
    )
    key_b = ApiKey(
        organization_id=org_b.id,
        name="Beta Prometheus",
        key_prefix=prefix_b,
        key_hash=hash_b,
        scopes=["ingest:alerts"],
        created_by=bob_admin.id,
        is_active=True,
    )
    pg_db.add_all([key_a, key_b])
    await pg_db.commit()

    return {
        "org_a": org_a,
        "org_b": org_b,
        "alice_admin": alice_admin,
        "alice_eng": alice_eng,
        "bob_admin": bob_admin,
        "bob_viewer": bob_viewer,
        "raw_a": raw_a,
        "raw_b": raw_b,
        "key_a": key_a,
        "key_b": key_b,
        "password": pw,
    }


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_pg_multitenant_duplicate_alerts_idempotency_and_slugs(
    pg_db,
    pg_session_factory,
    monkeypatch,
) -> None:
    """Identical slugs, rules, active dedup keys & idempotency keys stay independent per org."""
    await rate_limiter.reset()
    monkeypatch.setattr("app.api.v1.webhooks._dispatch_push_background", AsyncMock())
    ctx = await _setup_two_orgs(pg_db)
    org_a, org_b = ctx["org_a"], ctx["org_b"]

    # Both orgs create same-slug teams, services, and same-named correlation rules
    pg_db.add_all(
        [
            Team(organization_id=org_a.id, name="Core SRE", slug="core-sre"),
            Team(organization_id=org_b.id, name="Core SRE", slug="core-sre"),
            Service(
                organization_id=org_a.id,
                slug="checkout-api",
                name="Acme Checkout",
                default_severity="P1",
            ),
            Service(
                organization_id=org_b.id,
                slug="checkout-api",
                name="Beta Checkout",
                default_severity="P1",
            ),
            CorrelationRule(
                organization_id=org_a.id,
                name="Prod Outage Rule",
                priority=10,
                match_labels={"env": "prod"},
                group_by_keys=["env", "service"],
                time_window_seconds=1800,
            ),
            CorrelationRule(
                organization_id=org_b.id,
                name="Prod Outage Rule",
                priority=10,
                match_labels={"env": "prod"},
                group_by_keys=["env", "service"],
                time_window_seconds=1800,
            ),
        ]
    )
    await pg_db.commit()

    async def _override_db():
        yield pg_db

    app.dependency_overrides[get_db] = _override_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            payload = {
                "version": "4",
                "status": "firing",
                "alerts": [
                    {
                        "status": "firing",
                        "labels": {
                            "alertname": "Checkout5xxSpike",
                            "severity": "critical",
                            "service": "checkout-api",
                            "env": "prod",
                            "instance": "pod-1:8080",
                        },
                        "annotations": {"summary": "Checkout 5xx > 10%"},
                        "startsAt": datetime.now(UTC).isoformat(),
                    }
                ],
            }

            # Same Idempotency-Key + identical firing payload in BOTH organizations -> 201 + 201
            res_a = await client.post(
                "/api/v1/alerts/webhook",
                headers={
                    "Authorization": f"Bearer {ctx['raw_a']}",
                    "Idempotency-Key": "shared-retry-key-1",
                },
                json=payload,
            )
            res_b = await client.post(
                "/api/v1/alerts/webhook",
                headers={
                    "Authorization": f"Bearer {ctx['raw_b']}",
                    "Idempotency-Key": "shared-retry-key-1",
                },
                json=payload,
            )
            assert res_a.status_code == 201
            assert res_b.status_code == 201
            inc_a_id = uuid.UUID(res_a.json()["outcomes"][0]["incident_id"])
            inc_b_id = uuid.UUID(res_b.json()["outcomes"][0]["incident_id"])
            assert inc_a_id != inc_b_id

            # Concurrent duplicate alerts sent simultaneously across Org A & Org B stay isolated
            async def _send_concurrent(org_id: uuid.UUID):
                async with pg_session_factory() as sess:
                    batch = adapt_webhook_payload(payload)
                    summary, _, _ = await ingest_normalized_batch(
                        sess, batch, organization_id=org_id
                    )
                    return summary

            burst_results = await asyncio.gather(
                _send_concurrent(org_a.id),
                _send_concurrent(org_a.id),
                _send_concurrent(org_b.id),
            )
            assert all(
                r.deduplicated_alerts == 1 and r.created_incidents == 0 for r in burst_results
            )

            alerts_a = (
                await pg_db.execute(select(Alert).where(Alert.organization_id == org_a.id))
            ).scalars().all()
            alerts_b = (
                await pg_db.execute(select(Alert).where(Alert.organization_id == org_b.id))
            ).scalars().all()
            assert len(alerts_a) == 1 and alerts_a[0].occurrence_count == 3
            assert len(alerts_b) == 1 and alerts_b[0].occurrence_count == 2
            assert alerts_a[0].dedup_key == alerts_b[0].dedup_key
            assert alerts_a[0].id != alerts_b[0].id
    finally:
        app.dependency_overrides.clear()


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_pg_multitenant_api_and_triage_isolation(pg_db, monkeypatch) -> None:
    """Verify full cross-org isolation on auth, APIs, triage, admin, Slack & Web Push."""
    await rate_limiter.reset()
    monkeypatch.setattr("app.api.v1.webhooks._dispatch_push_background", AsyncMock())
    settings = get_settings()
    monkeypatch.setattr(settings, "SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/B/ENV")
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "pub-phase-b")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "priv-phase-b")

    ctx = await _setup_two_orgs(pg_db)
    org_a, org_b = ctx["org_a"], ctx["org_b"]

    async def _override_db():
        yield pg_db

    app.dependency_overrides[get_db] = _override_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            async def _login(email: str) -> str:
                res = await client.post(
                    "/api/v1/auth/login",
                    json={"email": email, "password": ctx["password"]},
                )
                assert res.status_code == 200
                return res.json()["access_token"]

            tok_a_admin = await _login(ctx["alice_admin"].email)
            tok_b_admin = await _login(ctx["bob_admin"].email)
            tok_b_viewer = await _login(ctx["bob_viewer"].email)

            # Seed Org A & Org B resources through their own authenticated APIs
            h_a = {"Authorization": f"Bearer {tok_a_admin}"}
            h_b = {"Authorization": f"Bearer {tok_b_admin}"}
            h_bv = {"Authorization": f"Bearer {tok_b_viewer}"}

            svc_a = (
                await client.post(
                    "/api/v1/services",
                    headers=h_a,
                    json={"slug": "orders-api", "name": "Acme Orders", "default_severity": "P1"},
                )
            )
            svc_b = (
                await client.post(
                    "/api/v1/services",
                    headers=h_b,
                    json={"slug": "billing-api", "name": "Beta Billing", "default_severity": "P1"},
                )
            )
            assert svc_a.status_code == 201 and svc_b.status_code == 201
            svc_a_id = svc_a.json()["id"]
            svc_b_id = svc_b.json()["id"]

            # Cross-org service dependency MUST be denied 404
            cross_dep = await client.post(
                "/api/v1/services/dependencies",
                headers=h_a,
                json={
                    "service_id": svc_a_id,
                    "depends_on_service_id": svc_b_id,
                    "dependency_type": "hard",
                },
            )
            assert cross_dep.status_code == 404

            rule_a = await client.post(
                "/api/v1/correlation-rules",
                headers=h_a,
                json={
                    "name": "Acme Rule",
                    "priority": 10,
                    "match_labels": {"env": "prod"},
                    "group_by_keys": ["service"],
                    "time_window_seconds": 1800,
                },
            )
            assert rule_a.status_code == 201
            rule_a_id = rule_a.json()["id"]

            now = datetime.now(UTC)
            sil_a = await client.post(
                "/api/v1/silences",
                headers=h_a,
                json={
                    "name": "Acme Window",
                    "matchers": [{"name": "env", "value": "qa"}],
                    "starts_at": (now - timedelta(minutes=5)).isoformat(),
                    "ends_at": (now + timedelta(minutes=30)).isoformat(),
                    "reason": "Scheduled maintenance",
                },
            )
            assert sil_a.status_code == 201
            sil_a_id = sil_a.json()["id"]

            # Ingest distinct incidents in Org A and Org B
            inc_a_res = await client.post(
                "/api/v1/alerts/webhook",
                headers={"Authorization": f"Bearer {ctx['raw_a']}"},
                json={"alert_name": "AcmeDBDown", "severity": "critical", "service": "orders-api"},
            )
            inc_b_res = await client.post(
                "/api/v1/alerts/webhook",
                headers={"Authorization": f"Bearer {ctx['raw_b']}"},
                json={
                    "alert_name": "BetaBillingError",
                    "severity": "warning",
                    "service": "billing-api",
                },
            )
            assert inc_a_res.status_code == 201 and inc_b_res.status_code == 201
            inc_a_id = inc_a_res.json()["outcomes"][0]["incident_id"]
            alert_a_id = inc_a_res.json()["outcomes"][0]["alert_id"]
            inc_b_id = inc_b_res.json()["outcomes"][0]["incident_id"]

            # Spoofed headers/query params MUST NEVER let Org B see Org A data
            spoof_headers = {
                **h_b,
                "X-Organization-ID": str(org_a.id),
                "X-Tenant-ID": str(org_a.id),
            }
            b_incidents = await client.get(
                f"/api/v1/incidents?organization_id={org_a.id}", headers=spoof_headers
            )
            assert b_incidents.status_code == 200
            b_inc_ids = [item["id"] for item in b_incidents.json()["items"]]
            assert b_inc_ids == [inc_b_id]
            assert inc_a_id not in b_inc_ids

            b_alerts = await client.get(
                f"/api/v1/alerts?organization_id={org_a.id}", headers=spoof_headers
            )
            assert b_alerts.status_code == 200
            assert [a["alert_name"] for a in b_alerts.json()["items"]] == ["BetaBillingError"]

            b_analytics = await client.get("/api/v1/analytics/summary", headers=h_b)
            assert b_analytics.status_code == 200
            assert b_analytics.json()["open_incidents"] == 1
            assert b_analytics.json()["critical_incidents"] == 0
            assert b_analytics.json()["warning_incidents"] == 1
            assert b_analytics.json()["total_alerts"] == 1

            # Admin users & API keys lists are strictly isolated
            b_users = await client.get("/api/v1/users", headers=h_b)
            assert b_users.status_code == 200
            assert {u["email"] for u in b_users.json()} == {
                ctx["bob_admin"].email,
                ctx["bob_viewer"].email,
            }
            b_keys = await client.get("/api/v1/api-keys", headers=h_b)
            assert [k["name"] for k in b_keys.json()] == ["Beta Prometheus"]

            # Viewer in Org B cannot mutate Org B or read audit logs
            assert (
                await client.post(f"/api/v1/incidents/{inc_b_id}/acknowledge", headers=h_bv)
            ).status_code == 403
            assert (await client.get("/api/v1/audit-logs", headers=h_bv)).status_code == 403

            # Direct cross-tenant UUID probing MUST return 404 across all endpoints
            assert (
                await client.get(f"/api/v1/incidents/{inc_a_id}", headers=h_b)
            ).status_code == 404
            assert (
                await client.get(f"/api/v1/incidents/{inc_a_id}/timeline", headers=h_b)
            ).status_code == 404
            assert (
                await client.post(f"/api/v1/incidents/{inc_a_id}/acknowledge", headers=h_b)
            ).status_code == 404
            assert (
                await client.post(f"/api/v1/incidents/{inc_a_id}/resolve", headers=h_b)
            ).status_code == 404
            assert (
                await client.post(
                    f"/api/v1/incidents/{inc_b_id}/assign",
                    headers=h_b,
                    json={"assigned_to": str(ctx["alice_eng"].id)},
                )
            ).status_code == 404
            assert (
                await client.post(
                    f"/api/v1/incidents/{inc_b_id}/merge",
                    headers=h_b,
                    json={"source_incident_ids": [inc_a_id], "reason": "cross-org test"},
                )
            ).status_code == 404
            assert (
                await client.get(f"/api/v1/alerts/{alert_a_id}", headers=h_b)
            ).status_code == 404
            assert (
                await client.get(f"/api/v1/alerts/{alert_a_id}/events", headers=h_b)
            ).status_code == 404
            assert (
                await client.patch(
                    f"/api/v1/correlation-rules/{rule_a_id}",
                    headers=h_b,
                    json={"priority": 5},
                )
            ).status_code == 404
            assert (
                await client.delete(f"/api/v1/silences/{sil_a_id}", headers=h_b)
            ).status_code == 404
            assert (
                await client.patch(
                    f"/api/v1/users/{ctx['alice_eng'].id}",
                    headers=h_b,
                    json={"role": "admin"},
                )
            ).status_code == 404
            assert (
                await client.delete(f"/api/v1/api-keys/{ctx['key_a'].id}", headers=h_b)
            ).status_code == 404

            # Slack & Web Push isolation across organizations
            put_slack = await client.put(
                "/api/v1/integrations/slack",
                headers=h_a,
                json={
                    "webhook_url": "https://hooks.slack.com/services/T1/B1/ACMESECRET",
                    "channel_name": "#acme-alerts",
                    "min_severity": "P2",
                    "is_enabled": True,
                },
            )
            assert put_slack.status_code == 200
            status_b = await client.get("/api/v1/integrations/status", headers=h_b)
            assert status_b.status_code == 200
            assert status_b.json()["slack"]["configured"] is False
            assert status_b.json()["slack"]["masked_webhook_url"] is None

            sub_a_res = await client.post(
                "/api/v1/push/subscriptions",
                headers=h_a,
                json={
                    "endpoint": "https://fcm.googleapis.com/fcm/send/acme-device-1",
                    "keys": {"p256dh": "acme-p256dh-key", "auth": "acme-auth-secret"},
                    "platform": "desktop_pwa",
                    "min_severity": "P4",
                    "notify_on_resolved": True,
                },
            )
            assert sub_a_res.status_code == 201
            sub_a_id = sub_a_res.json()["id"]
            assert (
                await client.patch(
                    f"/api/v1/push/subscriptions/{sub_a_id}",
                    headers=h_b,
                    json={"min_severity": "P1"},
                )
            ).status_code == 404

            delivered_to: list[str] = []

            def _fake_send(sub_info: dict, _payload_json: str, *_args) -> int:
                delivered_to.append(sub_info["endpoint"])
                return 201

            monkeypatch.setattr(notification_service, "_send_single_webpush", _fake_send)
            sent_b = await dispatch_push_for_incident(
                pg_db,
                organization_id=org_b.id,
                incident_id=uuid.UUID(inc_b_id),
                title="Beta Incident",
                body="Org B alert",
                severity="P1",
                event_type="created",
            )
            assert sent_b == 0
            assert delivered_to == []

            sent_a = await dispatch_push_for_incident(
                pg_db,
                organization_id=org_a.id,
                incident_id=uuid.UUID(inc_a_id),
                title="Acme Incident",
                body="Org A alert",
                severity="P1",
                event_type="created",
            )
            assert sent_a == 1
            assert delivered_to == ["https://fcm.googleapis.com/fcm/send/acme-device-1"]
    finally:
        app.dependency_overrides.clear()


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_pg_multitenant_websocket_event_isolation(pg_db) -> None:
    """Real PostgreSQL NOTIFY events route exclusively to clients of the owning organization."""
    ctx = await _setup_two_orgs(pg_db)
    org_a, org_b = ctx["org_a"], ctx["org_b"]

    mgr = WebSocketManager()
    ws_a = _FakeWS()
    ws_b = _FakeWS()
    cid_a = await mgr.connect(ws_a, ctx["alice_admin"].id, "org_admin", organization_id=org_a.id)  # type: ignore[arg-type]
    cid_b = await mgr.connect(ws_b, ctx["bob_admin"].id, "org_admin", organization_id=org_b.id)  # type: ignore[arg-type]

    async def _forward(env: dict) -> None:
        await mgr.broadcast_event(env)

    event_bus.subscribe(_forward)
    await event_bus.start()
    try:
        async with asyncio.timeout(5.0):
            assert await event_bus.wait_connected()

        await ingest_normalized_batch(
            pg_db,
            adapt_webhook_payload(
                {
                    "alert_name": "AcmeIsolationEvent",
                    "severity": "critical",
                    "service": "orders-api",
                }
            ),
            organization_id=org_a.id,
        )

        for _ in range(30):
            if len(ws_a.sent_texts) >= 2:
                break
            await asyncio.sleep(0.05)

        assert len(ws_a.sent_texts) >= 2
        assert ws_b.sent_texts == []
        decoded_a = [json.loads(msg) for msg in ws_a.sent_texts]
        assert all(ev["payload"]["organization_id"] == str(org_a.id) for ev in decoded_a)
    finally:
        if _forward in event_bus._callbacks:
            event_bus._callbacks.remove(_forward)
        await mgr.disconnect(cid_a)
        await mgr.disconnect(cid_b)
        await event_bus.stop()
