"""Phase 6 real-time WebSocket authentication, filtering, event bus, and E2E tests."""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api.deps import get_current_user
from app.core.event_bus import event_bus
from app.core.ws_manager import _ALLOWED_WS_EVENT_TYPES, WebSocketManager, ws_manager
from app.main import app
from app.models.incident import Incident
from app.models.organization import LEGACY_ORG_ID
from app.models.service import Service
from app.models.user import User
from app.services.alert_adapters import adapt_webhook_payload
from app.services.incident_service import (
    acknowledge_incident,
    investigate_incident,
    resolve_incident,
)
from app.services.ingestion_service import ingest_normalized_batch

REQUIRED_PHASE6_EVENTS = {
    "alert.created",
    "alert.updated",
    "alert.deduplicated",
    "alert.resolved",
    "incident.created",
    "incident.updated",
    "incident.acknowledged",
    "incident.resolved",
    "incident.escalated",
    "service.health.updated",
}


class _FakeWebSocket:
    """In-memory ASGI WebSocket double for WebSocketManager unit tests."""

    def __init__(self) -> None:
        self.accepted = False
        self.closed = False
        self.sent_texts: list[str] = []

    async def accept(self) -> None:
        self.accepted = True

    async def send_text(self, data: str) -> None:
        self.sent_texts.append(data)

    async def send_json(self, data: object) -> None:
        self.sent_texts.append(json.dumps(data))

    async def close(self, code: int = 1000) -> None:
        self.closed = True


def _active_ws_count() -> int:
    return asyncio.run(ws_manager.active_count())


def _make_fake_user(role: str = "viewer") -> User:
    return User(
        id=uuid.uuid4(),
        email=f"{role}@intellitriage.local",
        password_hash="hashed",
        full_name=f"Test {role.title()}",
        role=role,
        is_active=True,
    )


def _issue_ticket_via_http(client: TestClient, role: str) -> str:
    fake_user = _make_fake_user(role=role)
    app.dependency_overrides[get_current_user] = lambda: fake_user
    try:
        res = client.post("/api/v1/auth/ws-ticket")
        assert res.status_code == 200
        return str(res.json()["ticket"])
    finally:
        app.dependency_overrides.clear()


def test_ws_rejects_missing_invalid_role_and_bad_parameters() -> None:
    """Reject missing/invalid tickets, disallowed roles, and malformed subscription params."""
    baseline = _active_ws_count()
    client = TestClient(app)

    # 1. Missing ticket query param
    with pytest.raises((WebSocketDisconnect, Exception)):
        with client.websocket_connect("/api/v1/ws/incidents") as ws:
            ws.receive_json()

    # 2. Unknown ticket
    with pytest.raises(WebSocketDisconnect) as exc_invalid:
        with client.websocket_connect("/api/v1/ws/incidents?ticket=invalid-ticket-xyz") as ws:
            ws.receive_json()
    assert exc_invalid.value.code == 1008

    # 3. Disallowed role
    assert ws_manager.is_role_allowed("guest") is False
    guest_ticket = _issue_ticket_via_http(client, role="guest")
    with pytest.raises(WebSocketDisconnect) as exc_role:
        with client.websocket_connect(f"/api/v1/ws/incidents?ticket={guest_ticket}") as ws:
            ws.receive_json()
    assert exc_role.value.code == 1008

    # 4. Invalid min_severity
    sev_ticket = _issue_ticket_via_http(client, role="responder")
    with pytest.raises(WebSocketDisconnect) as exc_sev:
        with client.websocket_connect(
            f"/api/v1/ws/incidents?ticket={sev_ticket}&min_severity=P9"
        ) as ws:
            ws.receive_json()
    assert exc_sev.value.code == 1008

    # 5. Invalid service_id UUID
    svc_ticket = _issue_ticket_via_http(client, role="responder")
    with pytest.raises(WebSocketDisconnect) as exc_svc:
        with client.websocket_connect(
            f"/api/v1/ws/incidents?ticket={svc_ticket}&service_id=not-a-uuid"
        ) as ws:
            ws.receive_json()
    assert exc_svc.value.code == 1008

    assert _active_ws_count() == baseline


def test_ws_authenticated_connect_heartbeat_disconnect_and_reconnect() -> None:
    """Authenticated WS connects cleanly, handles ping/pong, cleans up, and reconnects safely."""
    baseline = _active_ws_count()
    client = TestClient(app)

    svc_id = str(uuid.uuid4())
    ticket_one = _issue_ticket_via_http(client, role="viewer")

    with client.websocket_connect(
        f"/api/v1/ws/incidents?ticket={ticket_one}&min_severity=p2&service_id={svc_id}"
    ) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "system.connected"
        assert "conn_id" in hello["payload"]
        assert _active_ws_count() == baseline + 1

        ws.send_text("ping")
        assert ws.receive_text() == "pong"

        ws.send_text(json.dumps({"type": "ping"}))
        pong_envelope = ws.receive_json()
        assert pong_envelope["type"] == "system.pong"

    # Disconnecting removes the client cleanly
    assert _active_ws_count() == baseline

    # Reusing the burned single-use ticket fails; issuing a new ticket reconnects cleanly
    with pytest.raises(WebSocketDisconnect) as exc_replay:
        with client.websocket_connect(f"/api/v1/ws/incidents?ticket={ticket_one}") as ws:
            ws.receive_json()
    assert exc_replay.value.code == 1008

    ticket_two = _issue_ticket_via_http(client, role="responder")
    with client.websocket_connect(f"/api/v1/ws/incidents?ticket={ticket_two}") as ws:
        hello2 = ws.receive_json()
        assert hello2["type"] == "system.connected"
        assert "conn_id" in hello2["payload"]
        assert _active_ws_count() == baseline + 1

    assert _active_ws_count() == baseline


@pytest.mark.asyncio
async def test_ws_manager_event_filtering_scoping_and_secret_redaction() -> None:
    """Verify event allowlist, service/severity scoping, and recursive secret scrubbing."""
    assert REQUIRED_PHASE6_EVENTS.issubset(_ALLOWED_WS_EVENT_TYPES)

    manager = WebSocketManager()
    svc_a = str(uuid.uuid4())
    svc_b = str(uuid.uuid4())

    ws_scoped = _FakeWebSocket()
    ws_all = _FakeWebSocket()
    cid_scoped = await manager.connect(
        ws_scoped,  # type: ignore[arg-type]
        uuid.uuid4(),
        "responder",
        min_severity="P2",
        service_id=svc_a,
    )
    cid_all = await manager.connect(ws_all, uuid.uuid4(), "admin")  # type: ignore[arg-type]

    # Disallowed custom event is dropped
    await manager.broadcast_event(
        {
            "event_id": "e0",
            "type": "custom.unlisted",
            "timestamp": datetime.now(UTC).isoformat(),
            "payload": {
                "organization_id": str(LEGACY_ORG_ID),
                "severity": "P1",
                "service_id": svc_a,
            },
        }
    )
    assert len(ws_all.sent_texts) == 0

    # Lower-severity (P3) event for svc_a goes to ws_all only, not min_severity=P2 client
    await manager.broadcast_event(
        {
            "event_id": "e1",
            "type": "alert.deduplicated",
            "timestamp": datetime.now(UTC).isoformat(),
            "payload": {
                "organization_id": str(LEGACY_ORG_ID),
                "severity": "P3",
                "service_id": svc_a,
                "occurrence_count": 4,
            },
        }
    )
    assert len(ws_scoped.sent_texts) == 0
    assert len(ws_all.sent_texts) == 1

    # P1 event on unrelated service svc_b goes to ws_all only, not svc_a-scoped client
    await manager.broadcast_event(
        {
            "event_id": "e2",
            "type": "incident.created",
            "timestamp": datetime.now(UTC).isoformat(),
            "payload": {
                "organization_id": str(LEGACY_ORG_ID),
                "severity": "P1",
                "service_id": svc_b,
            },
        }
    )
    assert len(ws_scoped.sent_texts) == 0
    assert len(ws_all.sent_texts) == 2

    # P1 event for svc_a with accidental nested secret keys -> delivered AND redacted
    await manager.broadcast_event(
        {
            "event_id": "e3",
            "type": "incident.escalated",
            "timestamp": datetime.now(UTC).isoformat(),
            "payload": {
                "organization_id": str(LEGACY_ORG_ID),
                "severity": "P1",
                "service_id": svc_a,
                "api_key": "it_secret_123",
                "headers": {"Authorization": "Bearer supersecret"},
                "nested": {"webhook_secret": "whsec_xyz", "safe_note": "CPU spiked"},
            },
        }
    )
    assert len(ws_scoped.sent_texts) == 1
    assert len(ws_all.sent_texts) == 3

    delivered = json.loads(ws_scoped.sent_texts[0])
    assert delivered["type"] == "incident.escalated"
    assert "api_key" not in delivered["payload"]
    assert "Authorization" not in delivered["payload"]["headers"]
    assert "webhook_secret" not in delivered["payload"]["nested"]
    assert delivered["payload"]["nested"]["safe_note"] == "CPU spiked"

    await manager.disconnect(cid_scoped)
    await manager.disconnect(cid_all)
    assert await manager.active_count() == 0


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_notify_emits_all_phase6_events_end_to_end(pg_db) -> None:
    """Verify PostgreSQL LISTEN/NOTIFY delivers all 10 domain event types from real TXs."""
    received: list[dict] = []
    active = True

    async def _collect(ev: dict) -> None:
        if active:
            received.append(ev)

    event_bus.subscribe(_collect)
    await event_bus.start()
    await event_bus.wait_connected()

    try:
        svc = Service(slug="payments-api", name="Payments API", default_severity="P2")
        admin = User(
            email="phase6-admin@intellitriage.local",
            password_hash="hashed",
            full_name="Phase 6 Admin",
            role="admin",
            is_active=True,
        )
        pg_db.add_all([svc, admin])
        await pg_db.commit()
        await pg_db.refresh(svc)
        await pg_db.refresh(admin)

        t0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)

        # 1. Firing warning alert -> alert.created, incident.created, service.health.updated
        await ingest_normalized_batch(
            pg_db,
            adapt_webhook_payload(
                {
                    "alert_name": "PaymentsLatency",
                    "severity": "warning",
                    "service": "payments-api",
                    "env": "prod",
                    "cluster": "us-east-1",
                    "starts_at": t0.isoformat(),
                }
            ),
        )

        # 2. Repeat firing alert with updated summary -> alert.deduplicated, alert.updated
        await ingest_normalized_batch(
            pg_db,
            adapt_webhook_payload(
                {
                    "alert_name": "PaymentsLatency",
                    "severity": "warning",
                    "service": "payments-api",
                    "env": "prod",
                    "cluster": "us-east-1",
                    "summary": "p99 exceeded 1200ms",
                    "starts_at": (t0 + timedelta(seconds=10)).isoformat(),
                }
            ),
        )

        # 3. Correlated critical alert -> alert.created, incident.escalated, service.health.updated
        await ingest_normalized_batch(
            pg_db,
            adapt_webhook_payload(
                {
                    "alert_name": "Payments5xxBurst",
                    "severity": "critical",
                    "service": "payments-api",
                    "env": "prod",
                    "cluster": "us-east-1",
                    "starts_at": (t0 + timedelta(seconds=20)).isoformat(),
                }
            ),
        )

        incident = (
            await pg_db.execute(select(Incident).order_by(Incident.created_at.desc()).limit(1))
        ).scalar_one()

        # 4. Investigate -> incident.updated, service.health.updated
        await investigate_incident(
            pg_db,
            incident_id=incident.id,
            actor=admin,
            note="Tracing gateway errors",
            actor_ip="127.0.0.1",
        )

        # 5. Acknowledge -> incident.acknowledged, service.health.updated
        await acknowledge_incident(
            pg_db,
            incident_id=incident.id,
            actor=admin,
            note="On-call engaged",
            actor_ip="127.0.0.1",
        )

        # 6. Resolve while alerts still firing -> incident.resolved, alert.updated, service.health
        await resolve_incident(
            pg_db,
            incident_id=incident.id,
            actor=admin,
            resolution_note="Rolled back bad deploy",
            actor_ip="127.0.0.1",
        )

        # 7. New alert then incoming resolved webhook -> alert.resolved, service.health.updated
        t1 = t0 + timedelta(hours=2)
        await ingest_normalized_batch(
            pg_db,
            adapt_webhook_payload(
                {
                    "alert_name": "PaymentsDbPool",
                    "severity": "high",
                    "service": "payments-api",
                    "env": "prod",
                    "cluster": "us-east-1",
                    "starts_at": t1.isoformat(),
                }
            ),
        )
        await ingest_normalized_batch(
            pg_db,
            adapt_webhook_payload(
                {
                    "alert_name": "PaymentsDbPool",
                    "status": "resolved",
                    "severity": "high",
                    "service": "payments-api",
                    "env": "prod",
                    "cluster": "us-east-1",
                    "starts_at": t1.isoformat(),
                    "ends_at": (t1 + timedelta(minutes=2)).isoformat(),
                }
            ),
        )

        deadline = asyncio.get_running_loop().time() + 5.0
        while asyncio.get_running_loop().time() < deadline:
            seen_types = {e.get("type") for e in received}
            if REQUIRED_PHASE6_EVENTS.issubset(seen_types):
                break
            await asyncio.sleep(0.05)

        seen_types = {e.get("type") for e in received}
        missing = REQUIRED_PHASE6_EVENTS - seen_types
        assert not missing, f"Missing Postgres NOTIFY events: {missing}; got {seen_types}"

        for ev in received:
            assert isinstance(ev.get("event_id"), str) and ev["event_id"]
            assert isinstance(ev.get("timestamp"), str) and ev["timestamp"]
            assert isinstance(ev.get("payload"), dict)
    finally:
        active = False
        await event_bus.stop()
