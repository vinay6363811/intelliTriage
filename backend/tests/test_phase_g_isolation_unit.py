"""Phase G unit tests: cross-org WS routing, RCA classification & notification checks."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.deps import TenantContext, get_tenant_context
from app.core.exceptions import NotFoundError
from app.core.ws_manager import WebSocketManager
from app.db.session import get_db
from app.main import app
from app.models.notification import NotificationLog
from app.services.notification_service import list_push_deliveries
from app.services.phase_g_analytics_service import _classify_incident_rca


class _FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.closed = False

    async def accept(self) -> None:
        return None

    async def send_json(self, data: dict) -> None:
        self.sent.append(data)

    async def close(self, **_kwargs) -> None:
        self.closed = True


class _ScalarsResult:
    def __init__(self, rows) -> None:
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows

    def scalar_one_or_none(self):
        return self._rows


@pytest.mark.asyncio
async def test_phase_g_ws_manager_allows_all_tenant_roles_and_fails_closed() -> None:
    """WS manager authorizes org_admin/engineer/viewer & isolates shared service IDs."""
    mgr = WebSocketManager()
    assert mgr.is_role_allowed("org_admin") is True
    assert mgr.is_role_allowed("engineer") is True
    assert mgr.is_role_allowed("viewer") is True
    assert mgr.is_role_allowed("guest") is False

    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    shared_service = str(uuid.uuid4())

    ws_a = _FakeWebSocket()
    ws_b = _FakeWebSocket()
    cid_a = await mgr.connect(
        ws_a,  # type: ignore[arg-type]
        user_id=uuid.uuid4(),
        role="viewer",
        service_id=shared_service,
        organization_id=org_a,
    )
    cid_b = await mgr.connect(
        ws_b,  # type: ignore[arg-type]
        user_id=uuid.uuid4(),
        role="engineer",
        service_id=shared_service,
        organization_id=org_b,
    )

    try:
        # Event missing organization_id must fail closed and deliver to nobody
        await mgr.broadcast_event(
            {
                "event_id": str(uuid.uuid4()),
                "type": "incident.created",
                "timestamp": datetime.now(UTC).isoformat(),
                "payload": {"incident_id": str(uuid.uuid4()), "service_id": shared_service},
            }
        )
        assert ws_a.sent == []
        assert ws_b.sent == []

        # Event with shared service_id but org_b ownership routes strictly to ws_b
        await mgr.broadcast_event(
            {
                "event_id": str(uuid.uuid4()),
                "type": "incident.escalated",
                "timestamp": datetime.now(UTC).isoformat(),
                "payload": {
                    "organization_id": str(org_b),
                    "incident_id": str(uuid.uuid4()),
                    "service_id": shared_service,
                    "severity": "P1",
                    "webhook_url": "https://hooks.slack.com/services/SECRET",
                },
            }
        )
        assert ws_a.sent == []
        assert len(ws_b.sent) == 1
        assert ws_b.sent[0]["type"] == "incident.escalated"
        assert "webhook_url" not in ws_b.sent[0]["payload"]
    finally:
        await mgr.disconnect(cid_a)
        await mgr.disconnect(cid_b)


def test_phase_g_deterministic_rca_classifier() -> None:
    """Deterministic RCA classifier distinguishes dependency, resource, loop & single signals."""
    a_cpu = SimpleNamespace(
        alert_name="HighCPUUsage", labels={"service": "api"}, occurrence_count=1
    )
    a_mem = SimpleNamespace(
        alert_name="OOMMemoryPressure", labels={"service": "api"}, occurrence_count=1
    )
    a_loop = SimpleNamespace(alert_name="HealthcheckFlap", labels={}, occurrence_count=8)

    dep_link = SimpleNamespace(correlation_reason="service_dependency:api->db")
    assert _classify_incident_rca([a_cpu], [dep_link]) == "service_dependency"  # type: ignore[list-item]
    assert _classify_incident_rca([a_cpu, a_mem], []) == "infrastructure_saturation"  # type: ignore[list-item]
    assert _classify_incident_rca([a_loop], []) == "noise_loop"  # type: ignore[list-item]
    assert _classify_incident_rca([a_cpu], []) == "single_signal"  # type: ignore[list-item]


@pytest.mark.asyncio
async def test_phase_g_push_deliveries_and_test_push_cross_org_guard() -> None:
    """Push delivery logs scope by org and test push blocks foreign incident IDs."""
    org_a = uuid.uuid4()
    user_eng = uuid.uuid4()

    db = MagicMock()
    sample_log = NotificationLog(
        id=uuid.uuid4(),
        organization_id=org_a,
        incident_id=uuid.uuid4(),
        user_id=user_eng,
        channel="webpush",
        status="sent",
        dedup_tag="webpush:123:created:P1",
        attempt_count=1,
        error_message=None,
        sent_at=datetime.now(UTC),
    )
    db.execute = AsyncMock(return_value=_ScalarsResult([sample_log]))

    rows = await list_push_deliveries(
        db,
        organization_id=org_a,
        user_id=user_eng,
        is_org_admin=False,
        limit=10,
    )
    assert len(rows) == 1
    assert rows[0].organization_id == org_a
    # Non-admin query must filter both organization_id and user_id
    compiled = str(db.execute.call_args.args[0])
    assert "notification_logs.organization_id" in compiled
    assert "notification_logs.user_id" in compiled

    # Cross-org incident_id in POST /api/v1/push/test fails closed with 404
    import httpx
    from httpx import ASGITransport

    fake_user = SimpleNamespace(id=user_eng, role="responder", is_active=True)
    fake_tenant = TenantContext(user=fake_user, organization_id=org_a, role="engineer")  # type: ignore[arg-type]

    db_not_found = MagicMock()
    db_not_found.execute = AsyncMock(return_value=_ScalarsResult(None))

    async def _override_db():
        yield db_not_found

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_tenant_context] = lambda: fake_tenant
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            res = await client.post(
                "/api/v1/push/test",
                json={"severity": "P1", "incident_id": str(uuid.uuid4())},
            )
            assert res.status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_phase_g_not_found_import_clean() -> None:
    """Sanity check NotFoundError remains cleanly typed."""
    err = NotFoundError("Incident not found")
    assert err.status_code == 404
