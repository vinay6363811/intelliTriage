"""Tests for incident lifecycle state machine transitions, severity scoring, and RCA."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.exceptions import InvalidStateTransitionError
from app.models.alert import Alert
from app.models.incident import Incident
from app.models.user import User
from app.services.deduplication_service import priority_score_for_severity, severity_rank
from app.services.incident_service import (
    acknowledge_incident,
    build_root_cause_hypotheses,
    investigate_incident,
    reopen_incident,
    resolve_incident,
)


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


def _actor() -> User:
    return User(
        id=uuid.uuid4(),
        email="sre@intellitriage.local",
        password_hash="x",
        full_name="SRE OnCall",
        role="responder",
        is_active=True,
        timezone="UTC",
    )


def _incident(status: str = "triggered", severity: str = "P1") -> Incident:
    now = datetime.now(UTC)
    return Incident(
        id=uuid.uuid4(),
        incident_number=101,
        title="Checkout API 5xx Surge",
        summary="High 5xx rate",
        severity=severity,
        status=status,
        correlation_key="svc:checkout-api",
        priority_score=priority_score_for_severity(severity),
        alert_count=2,
        firing_alert_count=2,
        first_triggered_at=now - timedelta(minutes=5),
        last_alert_at=now,
        metadata_json={},
    )


def test_severity_ranking_and_priority_scoring() -> None:
    assert severity_rank("P1") > severity_rank("P2") > severity_rank("P3") > severity_rank("P4")
    assert priority_score_for_severity("P1") == 100
    assert priority_score_for_severity("P2") == 75
    assert priority_score_for_severity("P3") == 50
    assert priority_score_for_severity("P4") == 25


def test_root_cause_hypotheses_synthesize_dependency_saturation_and_repetition() -> None:
    now = datetime.now(UTC)
    inc = _incident(status="triggered", severity="P1")
    a1 = Alert(
        id=uuid.uuid4(),
        incident_id=inc.id,
        fingerprint="fp-db",
        dedup_key="prom:db-down",
        alert_name="PostgresPrimaryPoolExhausted",
        status="firing",
        severity="critical",
        source="prometheus",
        labels={"service": "postgres-primary", "instance": "pg-01", "cluster": "us-east-1"},
        annotations={},
        starts_at=now - timedelta(minutes=3),
        first_seen_at=now - timedelta(minutes=3),
        last_seen_at=now,
        occurrence_count=8,
        is_flapping=False,
        raw_payload={},
    )
    a2 = Alert(
        id=uuid.uuid4(),
        incident_id=inc.id,
        fingerprint="fp-cpu",
        dedup_key="prom:api-cpu",
        alert_name="CheckoutCPUSpike",
        status="firing",
        severity="high",
        source="prometheus",
        labels={"service": "checkout-api", "instance": "api-01", "cluster": "us-east-1"},
        annotations={},
        starts_at=now - timedelta(minutes=1),
        first_seen_at=now - timedelta(minutes=1),
        last_seen_at=now,
        occurrence_count=2,
        is_flapping=False,
        raw_payload={},
    )
    inc.alerts = [a1, a2]
    links = [
        SimpleNamespace(
            alert_id=a1.id,
            correlation_reason="service_dependency:checkout-api<->postgres-primary",
            correlation_score=90,
        ),
        SimpleNamespace(
            alert_id=a2.id,
            correlation_reason="same_cluster",
            correlation_score=80,
        ),
    ]

    hyps = build_root_cause_hypotheses(inc, links)  # type: ignore[arg-type]
    categories = {h.category for h in hyps}
    assert "service_dependency" in categories
    assert "infrastructure_saturation" in categories
    assert "persistent_fault" in categories


@pytest.mark.asyncio
async def test_incident_status_lifecycle_and_invalid_transitions(monkeypatch) -> None:
    actor = _actor()
    monkeypatch.setattr("app.services.incident_service.event_bus.publish_in_tx", AsyncMock())

    inc = _incident(status="triggered")
    inc.alerts = []
    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(inc))
    db.add = MagicMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()

    acked = await acknowledge_incident(
        db,
        incident_id=inc.id,
        actor=actor,
        note="On it",
        actor_ip="127.0.0.1",
    )
    assert acked.status == "acknowledged"
    assert acked.acknowledged_at is not None

    investigating = await investigate_incident(
        db,
        incident_id=inc.id,
        actor=actor,
        note="Checking DB",
        actor_ip="127.0.0.1",
    )
    assert investigating.status == "investigating"

    resolved = await resolve_incident(
        db,
        incident_id=inc.id,
        actor=actor,
        resolution_note="Scaled connection pool",
        actor_ip="127.0.0.1",
    )
    assert resolved.status == "resolved"
    assert resolved.resolved_at is not None

    # Invalid transition: cannot acknowledge an already resolved incident
    with pytest.raises(InvalidStateTransitionError):
        await acknowledge_incident(
            db,
            incident_id=inc.id,
            actor=actor,
            note=None,
            actor_ip="127.0.0.1",
        )

    db.execute = AsyncMock(side_effect=[_ScalarResult(inc), _ScalarResult(None)])
    reopened = await reopen_incident(db, incident_id=inc.id, actor=actor, actor_ip="127.0.0.1")
    assert reopened.status == "investigating"
    assert reopened.resolved_at is None
