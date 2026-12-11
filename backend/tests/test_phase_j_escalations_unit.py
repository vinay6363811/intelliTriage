"""Phase J Stage J.1 unit tests: escalation schemas, RBAC, dedup tags & ack halt."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import ASGITransport
from pydantic import ValidationError

from app.api.deps import TenantContext, get_tenant_context
from app.core.config import get_settings
from app.db.session import get_db
from app.main import app
from app.models.user import User
from app.schemas.rules import EscalationPolicyCreate, EscalationStepCreate
from app.services import incident_service, notification_service, slack_service


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _ScalarsListResult:
    def __init__(self, items: list):
        self._items = items

    def scalars(self):
        return self

    def all(self):
        return self._items


def _tenant_for(role: str) -> TenantContext:
    uid = uuid.uuid4()
    org_id = uuid.uuid4()
    user = User(
        id=uid,
        email=f"{role}@acme.test",
        full_name=f"User {role}",
        password_hash="x",
        role="admin" if role == "org_admin" else ("responder" if role == "engineer" else "viewer"),
        default_organization_id=org_id,
        is_active=True,
        timezone="UTC",
    )
    return TenantContext(user=user, organization_id=org_id, role=role)


def test_escalation_policy_schema_validation() -> None:
    """Validate target bindings, unique step_order, and delay/order bounds."""
    uid = uuid.uuid4()
    policy = EscalationPolicyCreate(
        name="P1 Critical Policy",
        steps=[
            EscalationStepCreate(step_order=2, delay_minutes=15, target_type="all_responders"),
            EscalationStepCreate(step_order=1, delay_minutes=0, target_type="user", target_id=uid),
        ],
    )
    # Normalized in ascending step_order and all_responders clears target_id
    assert [s.step_order for s in policy.steps] == [1, 2]
    assert policy.steps[1].target_id is None

    with pytest.raises(ValidationError):
        EscalationPolicyCreate(
            name="Missing target_id",
            steps=[EscalationStepCreate(step_order=1, delay_minutes=5, target_type="team")],
        )

    with pytest.raises(ValidationError):
        EscalationPolicyCreate(
            name="Duplicate step_order",
            steps=[
                EscalationStepCreate(step_order=1, delay_minutes=0, target_type="all_responders"),
                EscalationStepCreate(step_order=1, delay_minutes=10, target_type="all_responders"),
            ],
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["viewer", "engineer"])
async def test_non_admin_blocked_from_catalog_and_escalation_mutations(role: str) -> None:
    """Only org_admin may mutate services, teams, team members, deps, or escalation policies."""
    ctx = _tenant_for(role)
    mock_db = MagicMock()
    mock_db.execute = AsyncMock(return_value=_ScalarsListResult([]))

    app.dependency_overrides[get_tenant_context] = lambda: ctx
    app.dependency_overrides[get_db] = lambda: mock_db

    sample_id = uuid.uuid4()
    uid = uuid.uuid4()
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            for method, path, body in [
                ("PATCH", f"/api/v1/services/{sample_id}", {"name": "Blocked"}),
                ("DELETE", f"/api/v1/services/{sample_id}", None),
                ("PATCH", f"/api/v1/teams/{sample_id}", {"name": "Blocked"}),
                ("DELETE", f"/api/v1/teams/{sample_id}", None),
                ("POST", f"/api/v1/teams/{sample_id}/members", {"user_id": str(uid)}),
                ("DELETE", f"/api/v1/teams/{sample_id}/members/{uid}", None),
                ("DELETE", f"/api/v1/services/dependencies/{sample_id}", None),
                (
                    "POST",
                    "/api/v1/escalation-policies",
                    {
                        "name": "Nope",
                        "steps": [
                            {
                                "step_order": 1,
                                "delay_minutes": 0,
                                "target_type": "all_responders",
                            }
                        ],
                    },
                ),
                ("PATCH", f"/api/v1/escalation-policies/{sample_id}", {"name": "Nope"}),
                ("DELETE", f"/api/v1/escalation-policies/{sample_id}", None),
            ]:
                resp = await client.request(method, path, json=body)
                assert resp.status_code == 403, f"{role} should fail {method} {path}: {resp.text}"

            # Read endpoints remain allowed for viewer/engineer
            get_policies = await client.get("/api/v1/escalation-policies")
            assert get_policies.status_code == 200
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_acknowledge_clears_next_escalation_at(monkeypatch) -> None:
    """Acknowledging a triggered incident clears pending escalation timer."""
    org_id = uuid.uuid4()
    actor = _tenant_for("engineer").user
    inc = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=org_id,
        incident_number=1001,
        title="Checkout Slow",
        summary=None,
        correlation_key="svc:checkout",
        status="triggered",
        severity="P1",
        priority_score=95,
        service_id=None,
        assigned_to=None,
        acknowledged_by=None,
        resolved_by=None,
        alert_count=1,
        firing_alert_count=1,
        first_triggered_at=datetime.now(UTC),
        last_alert_at=datetime.now(UTC),
        acknowledged_at=None,
        resolved_at=None,
        auto_resolve_enabled=True,
        auto_resolve_at=None,
        escalation_step=1,
        next_escalation_at=datetime.now(UTC) + timedelta(minutes=15),
        metadata_json={},
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    monkeypatch.setattr(
        incident_service,
        "_fetch_incident_for_update",
        AsyncMock(return_value=inc),
    )
    monkeypatch.setattr(incident_service, "record_audit_log", AsyncMock())
    monkeypatch.setattr(incident_service.event_bus, "publish_in_tx", AsyncMock())

    db = MagicMock()
    db.add = MagicMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()

    updated = await incident_service.acknowledge_incident(
        db,
        organization_id=org_id,
        incident_id=inc.id,
        actor=actor,
        note="Taking ownership",
        actor_ip="127.0.0.1",
    )
    assert updated.status == "acknowledged"
    assert updated.next_escalation_at is None
    assert updated.escalation_step == 1


@pytest.mark.asyncio
async def test_step_scoped_dedup_tags_and_empty_target_user_ids(monkeypatch) -> None:
    """Verify per-step escalation dedup tags prevent collision while honoring empty target lists."""
    settings = get_settings()
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "pub-test")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "priv-test")

    db = MagicMock()
    db.execute = AsyncMock()

    # Empty target_user_ids list must short-circuit to 0 pushes without DB broadcast
    sent_empty = await notification_service.dispatch_push_for_incident(
        db,
        organization_id=uuid.uuid4(),
        incident_id=uuid.uuid4(),
        title="Test",
        body="Escalation",
        severity="P1",
        event_type="escalated",
        target_user_ids=[],
        dedup_context="step-1",
    )
    assert sent_empty == 0
    db.execute.assert_not_called()

    # Verify Slack produces distinct dedup_tag per escalation step
    captured_tags: list[str] = []

    async def fake_resolve(_db, *, organization_id):
        return {
            "configured": False,
            "source": "database",
            "is_enabled": False,
            "channel_name": "#oncall",
            "min_severity": "P2",
            "event_preferences": {"created": True, "escalated": True},
        }

    monkeypatch.setattr(slack_service, "resolve_slack_runtime_config", fake_resolve)
    slack_db = MagicMock()
    slack_db.execute = AsyncMock(return_value=_ScalarResult(None))
    slack_db.add = lambda row: captured_tags.append(row.dedup_tag)
    slack_db.commit = AsyncMock()

    inc_id = uuid.uuid4()
    for step_ctx in ("step-1", "step-2"):
        await slack_service.dispatch_slack_for_incident(
            slack_db,
            organization_id=uuid.uuid4(),
            incident_id=inc_id,
            incident_number=101,
            title="Test",
            summary=None,
            severity="P1",
            status="triggered",
            affected_services=["checkout-api"],
            alert_count=1,
            firing_alert_count=1,
            event_type="escalated",
            dedup_context=step_ctx,
        )

    assert captured_tags == [
        f"slack:{inc_id}:escalated:step-1:P1",
        f"slack:{inc_id}:escalated:step-2:P1",
    ]
