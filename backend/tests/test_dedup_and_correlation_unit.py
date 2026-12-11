"""Unit tests for deduplication keys, silence matchers, and correlation rule evaluation."""

import uuid
from datetime import UTC, datetime, timedelta

from app.models.alert import Alert
from app.models.incident import CorrelationRule, Incident, IncidentAlert
from app.services.correlation_service import (
    IncidentCandidate,
    evaluate_correlation,
    select_correlated_incident,
)
from app.services.deduplication_service import (
    alert_to_incident_severity,
    compute_canonical_fingerprint,
    compute_dedup_key,
    evaluate_dedup_decision,
    normalize_alert_severity,
    normalize_source_type,
    severity_rank,
)
from app.services.incident_service import build_root_cause_hypotheses
from app.services.silence_service import alert_matches_silence


def test_dedup_key_ignores_ephemeral_labels_and_order() -> None:
    labels_a = {
        "alertname": "High5xx",
        "service": "checkout",
        "prometheus_replica": "prom-0",
        "env": "prod",
    }
    labels_b = {
        "env": "prod",
        "prometheus_replica": "prom-1",
        "service": "checkout",
        "alertname": "High5xx",
    }
    ignored = ["prometheus_replica", "replica"]
    assert compute_dedup_key("prometheus", labels_a, ignored) == compute_dedup_key(
        "prometheus", labels_b, ignored
    )
    assert compute_canonical_fingerprint(labels_a, ignored) == compute_canonical_fingerprint(
        labels_b, ignored
    )


def test_severity_normalization_and_ranking() -> None:
    assert normalize_alert_severity("CRITICAL") == "critical"
    assert normalize_alert_severity("page") == "critical"
    assert normalize_alert_severity("error") == "high"
    assert normalize_alert_severity("warn") == "warning"
    assert normalize_alert_severity("unknown") == "warning"

    assert alert_to_incident_severity("critical") == "P1"
    assert alert_to_incident_severity("high") == "P2"
    assert severity_rank("P1") > severity_rank("P2") > severity_rank("P3") > severity_rank("P4")


def test_silence_exact_and_regex_matchers() -> None:
    labels = {"env": "staging", "service": "checkout-api", "instance": "pod-abc-12"}
    assert (
        alert_matches_silence(
            labels,
            [
                {"name": "env", "value": "staging", "is_regex": False},
                {"name": "instance", "value": r"pod-abc-\d+", "is_regex": True},
            ],
        )
        is True
    )
    assert (
        alert_matches_silence(
            labels,
            [{"name": "env", "value": "prod", "is_regex": False}],
        )
        is False
    )


def test_correlation_rule_priority_and_default_fallback() -> None:
    rule_low_prio = CorrelationRule(
        id=uuid.uuid4(),
        name="CatchAllProd",
        priority=100,
        is_enabled=True,
        match_labels={"env": "prod"},
        group_by_keys=["env"],
        time_window_seconds=1800,
    )
    rule_high_prio = CorrelationRule(
        id=uuid.uuid4(),
        name="ProdClusterService",
        priority=10,
        is_enabled=True,
        match_labels={"env": "prod", "service": "regex:checkout.*"},
        group_by_keys=["env", "cluster", "service"],
        time_window_seconds=900,
        severity_override="P1",
    )

    decision = evaluate_correlation(
        {"env": "prod", "cluster": "us-east", "service": "checkout-api", "severity": "warning"},
        [rule_low_prio, rule_high_prio],
        default_window_seconds=1800,
    )
    assert decision.matched_rule_name == "ProdClusterService"
    assert decision.computed_severity == "P1"
    assert decision.time_window_seconds == 900
    assert "env=prod|cluster=us-east|service=checkout-api" in decision.correlation_key

    # Fallback when no rules match
    fallback = evaluate_correlation(
        {"env": "dev", "cluster": "eu-west", "service": "orders", "severity": "high"},
        [rule_high_prio],
        default_window_seconds=1800,
    )
    assert fallback.matched_rule_id is None
    assert fallback.correlation_key == "default:dev:eu-west:svc=orders"
    assert fallback.computed_severity == "P2"


def test_dedup_window_expiration_preserves_history_and_opens_new_window() -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    within = evaluate_dedup_decision(
        has_active_firing=True,
        active_last_seen_at=t0,
        incoming_status="firing",
        incoming_time=t0 + timedelta(seconds=120),
        dedup_window_seconds=300,
    )
    assert within.action == "duplicate"

    expired = evaluate_dedup_decision(
        has_active_firing=True,
        active_last_seen_at=t0,
        incoming_status="firing",
        incoming_time=t0 + timedelta(seconds=600),
        dedup_window_seconds=300,
    )
    assert expired.action == "expired_new"


def test_root_cause_hypotheses_derived_from_alerts_and_dependencies() -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    inc = Incident(
        id=uuid.uuid4(),
        incident_number=1001,
        title="Checkout cascade",
        correlation_key="default:prod:us-east-1:svc=postgres-primary",
        status="triggered",
        severity="P1",
        priority_score=100,
        alert_count=2,
        firing_alert_count=2,
        first_triggered_at=t0,
        last_alert_at=t0,
    )
    a1 = Alert(
        id=uuid.uuid4(),
        incident_id=inc.id,
        fingerprint="f1",
        dedup_key="prometheus:f1",
        alert_name="PostgresHighCPU",
        status="firing",
        severity="critical",
        source="prometheus",
        labels={"service": "postgres-primary"},
        annotations={},
        starts_at=t0,
        occurrence_count=6,
        is_flapping=False,
        first_seen_at=t0,
        last_seen_at=t0,
        last_payload_hash="h1",
        raw_payload={},
    )
    inc.alerts = [a1]
    link = IncidentAlert(
        incident_id=inc.id,
        alert_id=a1.id,
        correlation_reason="service_dependency:checkout-api<->postgres-primary",
        correlation_score=85,
    )
    hyps = build_root_cause_hypotheses(inc, [link])
    assert any(h.category == "service_dependency" for h in hyps)
    assert any(h.category == "persistent_fault" for h in hyps)


def test_source_and_severity_aliases_dedup_and_distinct_alerts_differ() -> None:
    ignored = ["prometheus_replica", "replica", "receive", "__replica__"]
    base_labels = {
        "alertname": "CheckoutLatencyHigh",
        "service": "checkout-api",
        "env": "prod",
        "cluster": "us-east-1",
        "instance": "pod-1",
        "severity": "error",
        "prometheus_replica": "prom-a",
    }
    alias_labels = {
        "alertname": "CheckoutLatencyHigh",
        "service": "checkout-api",
        "env": "prod",
        "cluster": "us-east-1",
        "instance": "pod-1",
        "severity": "P2",
        "REPLICA": "prom-b",
        "__replica__": "thanos-0",
    }
    different_labels = {**base_labels, "instance": "pod-2"}

    assert normalize_source_type("Prometheus") == "prometheus"
    assert normalize_source_type("alertmanager") == "prometheus"
    key_a = compute_dedup_key("Prometheus", base_labels, ignored)
    key_b = compute_dedup_key("alertmanager", alias_labels, ignored)
    key_diff = compute_dedup_key("prometheus", different_labels, ignored)

    assert key_a == key_b
    assert key_a != key_diff
    assert normalize_alert_severity("crit") == "critical"
    assert alert_to_incident_severity("critical") == "P1"
    assert alert_to_incident_severity("warning") == "P3"
    assert alert_to_incident_severity("info") == "P4"


def test_correlation_window_boundaries_out_of_order_and_infra_host() -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    candidate = IncidentCandidate(
        id=uuid.uuid4(),
        correlation_key="default:prod:us-east-1:svc=payments-api",
        service_slug="payments-api",
        env="prod",
        cluster="us-east-1",
        infra_host="node-07",
        first_triggered_at=t0,
        last_alert_at=t0 + timedelta(minutes=40),
    )

    # Exact 1800s boundary after last_alert_at matches; 1801s opens new incident
    payments_labels = {
        "alertname": "Latency",
        "service": "payments-api",
        "env": "prod",
        "cluster": "us-east-1",
    }
    boundary_match = select_correlated_incident(
        labels=payments_labels,
        alert_type="latency",
        incoming_time=candidate.last_alert_at + timedelta(seconds=1800),
        open_incidents=[candidate],
        dependency_edges=set(),
        rules=[],
        default_window_seconds=1800,
    )
    assert boundary_match.incident_id == candidate.id

    outside_match = select_correlated_incident(
        labels=payments_labels,
        alert_type="latency",
        incoming_time=candidate.last_alert_at + timedelta(seconds=1801),
        open_incidents=[candidate],
        dependency_edges=set(),
        rules=[],
        default_window_seconds=1800,
    )
    assert outside_match.incident_id is None

    # Delayed out-of-order alert inside incident [first, last] span (>30m total) matches
    mid_span = select_correlated_incident(
        labels={
            "alertname": "ErrorSpike",
            "service": "payments-api",
            "env": "prod",
            "cluster": "us-east-1",
        },
        alert_type="error_rate",
        incoming_time=t0 + timedelta(minutes=2),
        open_incidents=[candidate],
        dependency_edges=set(),
        rules=[],
        default_window_seconds=1800,
    )
    assert mid_span.incident_id == candidate.id

    # Delayed out-of-order alert 10m before first_triggered_at matches same infra host
    infra_match = select_correlated_incident(
        labels={
            "alertname": "NodeCPU",
            "service": "ingress",
            "env": "prod",
            "cluster": "us-east-1",
            "node": "node-07",
        },
        alert_type="cpu",
        incoming_time=t0 - timedelta(minutes=10),
        open_incidents=[candidate],
        dependency_edges=set(),
        rules=[],
        default_window_seconds=1800,
    )
    assert infra_match.incident_id == candidate.id
    assert infra_match.reason == "common_infrastructure:host=node-07"


def test_out_of_order_and_resolved_lifecycle_dedup_decisions() -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    # Stale resolve from before active first_seen_at -> noop
    stale_resolve = evaluate_dedup_decision(
        has_active_firing=True,
        active_first_seen_at=t0,
        active_last_seen_at=t0 + timedelta(minutes=5),
        incoming_status="resolved",
        incoming_time=t0 - timedelta(minutes=1),
        dedup_window_seconds=3600,
    )
    assert stale_resolve.action == "noop"

    # Out-of-order firing older than first_seen_at - window -> historical
    ancient_firing = evaluate_dedup_decision(
        has_active_firing=True,
        active_first_seen_at=t0,
        active_last_seen_at=t0 + timedelta(minutes=5),
        incoming_status="firing",
        incoming_time=t0 - timedelta(hours=2),
        dedup_window_seconds=3600,
    )
    assert ancient_firing.action == "historical"

    # Stale firing older than recent resolve -> historical (avoids false reopen)
    pre_resolve_firing = evaluate_dedup_decision(
        has_active_firing=False,
        active_last_seen_at=None,
        incoming_status="firing",
        incoming_time=t0 - timedelta(minutes=2),
        dedup_window_seconds=3600,
        recent_resolved_at=t0,
    )
    assert pre_resolve_firing.action == "historical"

    # Later firing after recent resolve -> new firing (flapping flagged inside flap window)
    refire = evaluate_dedup_decision(
        has_active_firing=False,
        active_last_seen_at=None,
        incoming_status="firing",
        incoming_time=t0 + timedelta(minutes=2),
        dedup_window_seconds=3600,
        recent_resolved_at=t0,
        flap_window_seconds=300,
    )
    assert refire.action == "new"
    assert refire.is_flapping is True
