"""Unit tests for FastAPI routes, OpenAPI schema, auth guards, CLI, and WS tickets."""

import uuid

import httpx
import pytest

from app.cli import generate_vapid_keys
from app.core.ws_manager import WebSocketManager
from app.main import app


@pytest.mark.asyncio
async def test_health_live_and_metrics_endpoints() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        live = await client.get("/health/live")
        assert live.status_code == 200
        assert live.json()["status"] == "ok"
        assert "X-Request-ID" in live.headers
        assert live.headers["X-Content-Type-Options"] == "nosniff"
        assert live.headers["X-Frame-Options"] == "DENY"

        metrics = await client.get("/metrics")
        assert metrics.status_code == 200
        assert "intellitriage_webhooks_total" in metrics.text

        schema = await client.get("/openapi.json")
        assert schema.status_code == 200
        paths = schema.json()["paths"]
        assert "/api/v1/alerts/webhook" in paths
        assert "/api/v1/webhooks/prometheus" in paths
        assert "/api/v1/incidents" in paths
        assert "/api/v1/incidents/{incident_id}/investigate" in paths
        assert "/api/v1/push/subscriptions" in paths


@pytest.mark.asyncio
async def test_protected_endpoints_reject_unauthenticated_requests() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Missing JWT -> 401
        inc_res = await client.get("/api/v1/incidents")
        assert inc_res.status_code == 401
        assert inc_res.json()["code"] == "unauthorized"

        # Invalid JWT -> 401
        bad_jwt = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": "Bearer invalid.jwt.token"},
        )
        assert bad_jwt.status_code == 401

        # Missing webhook API key -> 401
        wh_res = await client.post(
            "/api/v1/webhooks/prometheus",
            json={"alerts": [{"labels": {"alertname": "Test"}}]},
        )
        assert wh_res.status_code == 401

        # Refresh without cookie -> 401
        ref_res = await client.post("/api/v1/auth/refresh")
        assert ref_res.status_code == 401


@pytest.mark.asyncio
async def test_cors_allows_configured_local_origin() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        preflight = await client.options(
            "/health/live",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers.get("access-control-allow-origin") == "http://localhost:5173"


@pytest.mark.asyncio
async def test_ws_ticket_single_use_and_burn() -> None:
    from app.models.organization import LEGACY_ORG_ID

    manager = WebSocketManager()
    uid = uuid.uuid4()
    ticket, ttl = await manager.issue_ticket(uid, "responder")
    assert ttl > 0
    consumed = await manager.consume_ticket(ticket)
    assert consumed == (uid, "responder", LEGACY_ORG_ID)
    # Replay must fail
    assert await manager.consume_ticket(ticket) is None


def test_generate_vapid_keys_output(capsys: pytest.CaptureFixture[str]) -> None:
    generate_vapid_keys()
    out = capsys.readouterr().out
    assert "VAPID_PUBLIC_KEY=" in out
    assert "VAPID_PRIVATE_KEY=" in out


@pytest.mark.asyncio
async def test_seed_demo_data_builds_synthetic_users_services_and_incidents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify cli.seed_demo_data() constructs demo RBAC accounts, topology & 4 incidents."""
    from types import SimpleNamespace

    from app import cli
    from app.models.incident import Incident
    from app.models.service import Service
    from app.models.user import Team, User

    added_objects: list[object] = []
    inc_seq = 1001

    class _FakeScalar:
        def __init__(self, value):
            self._value = value

        def scalar_one(self):
            return self._value

        def scalar_one_or_none(self):
            return self._value

    class _FakeDemoSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, stmt):
            sql_text = str(stmt)
            if "FROM teams" in sql_text:
                return _FakeScalar(Team(id=uuid.uuid4(), name="Core SRE", slug="core-sre"))
            return _FakeScalar(None)

        def add(self, obj):
            if getattr(obj, "id", None) is None and hasattr(obj, "id"):
                obj.id = uuid.uuid4()
            added_objects.append(obj)

        async def flush(self):
            nonlocal inc_seq
            for obj in added_objects:
                if isinstance(obj, Incident) and getattr(obj, "incident_number", None) is None:
                    obj.incident_number = inc_seq
                    inc_seq += 1

        async def commit(self):
            return None

    async def _noop_seed_base():
        return None

    async def _noop_dispose():
        return None

    monkeypatch.setattr(cli, "seed_database", _noop_seed_base)
    monkeypatch.setattr(cli, "get_session_factory", lambda: _FakeDemoSession)
    monkeypatch.setattr(cli, "dispose_engine", _noop_dispose)
    _ = SimpleNamespace

    await cli.seed_demo_data()

    users = [o for o in added_objects if isinstance(o, User)]
    services = [o for o in added_objects if isinstance(o, Service)]
    incidents = [o for o in added_objects if isinstance(o, Incident)]
    assert len(users) == 3
    assert {u.role for u in users} == {"responder", "viewer"}
    assert len(services) == 7
    assert len(incidents) == 4
    assert {i.severity for i in incidents} == {"P1", "P2", "P3"}
    assert {i.status for i in incidents} == {
        "triggered",
        "acknowledged",
        "investigating",
        "resolved",
    }
