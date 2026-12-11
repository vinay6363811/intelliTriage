"""Automated tests for multi-session WebSocket broadcast, stale detection, and Postgres NOTIFY."""

import asyncio
import json
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core.event_bus import event_bus
from app.core.ws_manager import ws_manager
from app.main import app
from app.models.organization import LEGACY_ORG_ID


def test_multi_session_websocket_sync_and_severity_filter() -> None:
    """Simulate simultaneous PC and Android sessions receiving real backend events."""
    async def _on_event(env: dict) -> None:
        await ws_manager.broadcast_event(env)

    event_bus.subscribe(_on_event)
    try:
        client = TestClient(app)
        pc_ticket, _ = asyncio.run(ws_manager.issue_ticket(uuid.uuid4(), "responder"))
        mobile_ticket, _ = asyncio.run(ws_manager.issue_ticket(uuid.uuid4(), "responder"))

        with (
            client.websocket_connect(f"/api/v1/ws/incidents?ticket={pc_ticket}") as pc_ws,
            client.websocket_connect(
                f"/api/v1/ws/incidents?ticket={mobile_ticket}&min_severity=P1"
            ) as mobile_ws,
        ):
            pc_hello = pc_ws.receive_json()
            mob_hello = mobile_ws.receive_json()
            assert pc_hello["type"] == "system.connected"
            assert mob_hello["type"] == "system.connected"

            # Bidirectional ping/pong keepalive
            pc_ws.send_text("ping")
            assert pc_ws.receive_text() == "pong"

            # Broadcast P1 critical incident -> both PC and P1-filtered Android receive it
            p1_event = {
                "event_id": str(uuid.uuid4()),
                "type": "incident.created",
                "timestamp": datetime.now(UTC).isoformat(),
                "payload": {
                    "organization_id": str(LEGACY_ORG_ID),
                    "incident_id": str(uuid.uuid4()),
                    "incident_number": 1001,
                    "title": "Checkout 5xx Outage",
                    "severity": "P1",
                    "status": "triggered",
                },
            }
            asyncio.run(event_bus.emit_local(p1_event))

            pc_msg = pc_ws.receive_json()
            mob_msg = mobile_ws.receive_json()
            assert pc_msg["event_id"] == p1_event["event_id"]
            assert mob_msg["event_id"] == p1_event["event_id"]
            assert pc_msg["payload"]["title"] == "Checkout 5xx Outage"

            # Broadcast P3 event -> only unfiltered PC client receives it
            p3_event = {
                "event_id": str(uuid.uuid4()),
                "type": "incident.created",
                "timestamp": datetime.now(UTC).isoformat(),
                "payload": {
                    "organization_id": str(LEGACY_ORG_ID),
                    "incident_id": str(uuid.uuid4()),
                    "severity": "P3",
                    "title": "Disk 80%",
                },
            }
            asyncio.run(event_bus.emit_local(p3_event))
            assert pc_ws.receive_json()["event_id"] == p3_event["event_id"]

            # Acknowledge event -> updates across both devices
            ack_event = {
                "event_id": str(uuid.uuid4()),
                "type": "incident.acknowledged",
                "timestamp": datetime.now(UTC).isoformat(),
                "payload": {
                    "organization_id": str(LEGACY_ORG_ID),
                    "incident_id": p1_event["payload"]["incident_id"],
                    "severity": "P1",
                },
            }
            asyncio.run(event_bus.emit_local(ack_event))
            assert pc_ws.receive_json()["type"] == "incident.acknowledged"
            assert mobile_ws.receive_json()["type"] == "incident.acknowledged"
    finally:
        if _on_event in event_bus._callbacks:
            event_bus._callbacks.remove(_on_event)


def test_websocket_rejects_invalid_or_reused_ticket() -> None:
    client = TestClient(app)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/v1/ws/incidents?ticket=invalid-ticket-xyz"):
            pass

    ticket, _ = asyncio.run(ws_manager.issue_ticket(uuid.uuid4(), "viewer"))
    with client.websocket_connect(f"/api/v1/ws/incidents?ticket={ticket}") as ws:
        assert ws.receive_json()["type"] == "system.connected"

    # Reusing burned single-use ticket must be rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/api/v1/ws/incidents?ticket={ticket}"):
            pass


@pytest.mark.asyncio
async def test_stale_connection_detection() -> None:
    class _FakeWS:
        async def accept(self) -> None:
            return None

        async def send_json(self, _data: dict) -> None:
            return None

    conn_id = await ws_manager.connect(_FakeWS(), uuid.uuid4(), "responder")  # type: ignore[arg-type]
    try:
        assert await ws_manager.is_stale(conn_id, max_idle_seconds=5.0) is False
        await asyncio.sleep(0.06)
        assert await ws_manager.is_stale(conn_id, max_idle_seconds=0.05) is True
        await ws_manager.touch_connection(conn_id)
        assert await ws_manager.is_stale(conn_id, max_idle_seconds=5.0) is False
    finally:
        await ws_manager.disconnect(conn_id)


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_notify_end_to_end(pg_db) -> None:
    """Verify PostgreSQL pg_notify delivers committed events to LISTEN loop."""
    received: list[dict] = []

    async def _capture(env: dict) -> None:
        received.append(env)

    event_bus.subscribe(_capture)
    await event_bus.start()
    try:
        async with asyncio.timeout(5.0):
            assert await event_bus.wait_connected()
        await event_bus.publish_in_tx(
            pg_db,
            "incident.created",
            {"incident_id": str(uuid.uuid4()), "severity": "P1", "title": "PG Live Event"},
        )
        await pg_db.commit()
        for _ in range(20):
            if received:
                break
            await asyncio.sleep(0.1)
        assert len(received) >= 1
        assert json.loads(json.dumps(received[0]))["type"] == "incident.created"
    finally:
        if _capture in event_bus._callbacks:
            event_bus._callbacks.remove(_capture)
        await event_bus.stop()


def test_event_bus_defaults_to_configured_database_url() -> None:
    """Verify default LISTEN DSN uses configured DATABASE_URL and respects scoped overrides."""
    from app.core.config import get_settings
    from app.core.event_bus import PostgresEventBus, _to_asyncpg_dsn

    bus = PostgresEventBus()
    assert bus._resolve_listen_dsn() == _to_asyncpg_dsn(get_settings().DATABASE_URL)

    prev = bus.set_dsn_override("postgresql+asyncpg://u:p@127.0.0.1:5432/intellitriage_test")
    try:
        assert prev is None
        assert bus._resolve_listen_dsn() == "postgresql://u:p@127.0.0.1:5432/intellitriage_test"
    finally:
        bus.set_dsn_override(prev)

    assert bus._resolve_listen_dsn() == _to_asyncpg_dsn(get_settings().DATABASE_URL)
