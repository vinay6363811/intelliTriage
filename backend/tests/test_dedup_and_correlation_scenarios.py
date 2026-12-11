"""Controlled Scenarios 1-5 tests for IntelliTriage duplicate detection & incident correlation."""

import uuid
from datetime import UTC, datetime, timedelta

from app.services.alert_adapters import NormalizedAlert, adapt_webhook_payload
from app.services.correlation_service import (
    IncidentCandidate,
    select_correlated_incident,
)
from app.services.deduplication_service import (
    compute_dedup_key,
    evaluate_dedup_decision,
    infer_alert_type,
)


def _simulate_pipeline_in_memory(
    raw_webhooks: list[dict],
    *,
    dedup_window_seconds: int = 3600,
    correlation_window_seconds: int = 1800,
    dependency_edges: set[tuple[str, str]] | None = None,
    seen_idempotency_keys: dict[str, dict] | None = None,
) -> dict:
    """Run real adapter, dedup, and correlation engines deterministically over controlled inputs."""
    alerts_store: list[dict] = []
    alert_events_log: list[dict] = []
    incidents_store: list[dict] = []
    incident_alerts_links: list[dict] = []
    deps = dependency_edges or set()
    idem_cache = seen_idempotency_keys if seen_idempotency_keys is not None else {}

    for req in raw_webhooks:
        idem_key = req.get("idempotency_key")
        if idem_key and idem_key in idem_cache:
            continue

        batch = adapt_webhook_payload(req["payload"])
        for norm in batch.alerts:
            assert isinstance(norm, NormalizedAlert)
            t = norm.starts_at
            alert_type = infer_alert_type(norm.alert_name, norm.labels)
            d_key = compute_dedup_key(
                norm.source,
                norm.labels,
                ["prometheus_replica", "replica"],
                norm.fingerprint,
            )

            active = next(
                (a for a in alerts_store if a["dedup_key"] == d_key and a["status"] == "firing"),
                None,
            )
            decision = evaluate_dedup_decision(
                has_active_firing=active is not None,
                active_last_seen_at=active["last_seen_at"] if active else None,
                incoming_status=norm.status,
                incoming_time=t,
                dedup_window_seconds=dedup_window_seconds,
            )

            if decision.action == "duplicate" and active is not None:
                active["occurrence_count"] += 1
                active["duplicate_count"] += 1
                active["last_seen_at"] = max(active["last_seen_at"], t)
                alert_events_log.append(
                    {"alert_id": active["id"], "event_type": "deduplicated", "at": t}
                )
                continue

            if decision.action == "expired_new" and active is not None:
                active["status"] = "expired"

            open_candidates = [
                IncidentCandidate(
                    id=inc["id"],
                    correlation_key=inc["correlation_key"],
                    service_slug=inc["service_slug"],
                    env=inc["env"],
                    cluster=inc["cluster"],
                    infra_host=inc["infra_host"],
                    last_alert_at=inc["last_alert_at"],
                )
                for inc in incidents_store
                if inc["status"] != "resolved"
            ]
            corr = select_correlated_incident(
                labels=norm.labels,
                alert_type=alert_type,
                incoming_time=t,
                open_incidents=open_candidates,
                dependency_edges=deps,
                rules=[],
                default_window_seconds=correlation_window_seconds,
            )

            alert_id = uuid.uuid4()
            if corr.incident_id is None:
                inc_id = uuid.uuid4()
                inc_record = {
                    "id": inc_id,
                    "correlation_key": corr.decision.correlation_key,
                    "service_slug": norm.labels.get("service"),
                    "env": norm.labels.get("env", "default"),
                    "cluster": norm.labels.get("cluster", "default"),
                    "infra_host": norm.labels.get("node") or norm.labels.get("host"),
                    "status": "triggered",
                    "last_alert_at": t,
                }
                incidents_store.append(inc_record)
            else:
                inc_id = corr.incident_id
                target = next(i for i in incidents_store if i["id"] == inc_id)
                target["last_alert_at"] = max(target["last_alert_at"], t)

            alert_rec = {
                "id": alert_id,
                "incident_id": inc_id,
                "dedup_key": d_key,
                "alert_name": norm.alert_name,
                "alert_type": alert_type,
                "status": "firing",
                "occurrence_count": 1,
                "duplicate_count": 0,
                "first_seen_at": t,
                "last_seen_at": t,
            }
            alerts_store.append(alert_rec)
            alert_events_log.append({"alert_id": alert_id, "event_type": "received", "at": t})
            incident_alerts_links.append(
                {
                    "incident_id": inc_id,
                    "alert_id": alert_id,
                    "reason": corr.reason,
                    "score": corr.score,
                }
            )

        if idem_key:
            idem_cache[idem_key] = {"replayed": True}

    return {
        "incidents": incidents_store,
        "alerts": alerts_store,
        "alert_events": alert_events_log,
        "incident_alerts": incident_alerts_links,
    }


def test_scenario_1_ten_identical_alerts_detected_as_duplicates() -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    webhooks = [
        {
            "payload": {
                "version": "4",
                "alerts": [
                    {
                        "status": "firing",
                        "labels": {
                            "alertname": "Checkout5xxHigh",
                            "service": "checkout-api",
                            "instance": "pod-checkout-1",
                            "env": "prod",
                            "cluster": "us-east-1",
                            "severity": "critical",
                            "prometheus_replica": f"prom-{i % 2}",
                        },
                        "startsAt": (t0 + timedelta(seconds=i * 15)).isoformat(),
                    }
                ],
            }
        }
        for i in range(10)
    ]

    result = _simulate_pipeline_in_memory(webhooks, dedup_window_seconds=600)
    assert len(result["incidents"]) == 1
    assert len(result["alerts"]) == 1
    original = result["alerts"][0]
    assert original["occurrence_count"] == 10
    assert original["duplicate_count"] == 9
    assert original["first_seen_at"] == t0
    assert original["last_seen_at"] == t0 + timedelta(seconds=135)
    # Full duplicate history preserved (1 received + 9 deduplicated = 10 events)
    assert len(result["alert_events"]) == 10
    assert sum(1 for e in result["alert_events"] if e["event_type"] == "deduplicated") == 9


def test_scenario_2_cpu_memory_and_api_latency_correlate_across_related_services() -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    webhooks = [
        {
            "payload": {
                "alert_name": "PostgresHighCPU",
                "severity": "high",
                "source": "prometheus",
                "service": "postgres-primary",
                "env": "prod",
                "cluster": "us-east-1",
                "labels": {"node": "db-node-01"},
                "starts_at": t0.isoformat(),
            }
        },
        {
            "payload": {
                "alert_name": "PostgresMemoryPressure",
                "severity": "critical",
                "source": "prometheus",
                "service": "postgres-primary",
                "env": "prod",
                "cluster": "us-east-1",
                "labels": {"node": "db-node-01"},
                "starts_at": (t0 + timedelta(seconds=30)).isoformat(),
            }
        },
        {
            "payload": {
                "alert_name": "CheckoutAPILatencyHigh",
                "severity": "critical",
                "source": "prometheus",
                "service": "checkout-api",
                "env": "prod",
                "cluster": "us-east-1",
                "labels": {"node": "app-node-07"},
                "starts_at": (t0 + timedelta(seconds=60)).isoformat(),
            }
        },
    ]

    result = _simulate_pipeline_in_memory(
        webhooks,
        dependency_edges={("checkout-api", "postgres-primary")},
    )
    assert len(result["incidents"]) == 1
    assert len(result["alerts"]) == 3
    reasons = [link["reason"] for link in result["incident_alerts"]]
    assert "common_service:postgres-primary" in reasons[1]
    assert "service_dependency:checkout-api<->postgres-primary" in reasons[2]


def test_scenario_3_unrelated_services_at_same_time_stay_separate() -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    webhooks = [
        {
            "payload": {
                "alert_name": "MediaTranscoderQueueBacklog",
                "severity": "warning",
                "service": "media-transcoder",
                "env": "prod",
                "cluster": "us-east-1",
                "labels": {"node": "worker-node-1"},
                "starts_at": t0.isoformat(),
            }
        },
        {
            "payload": {
                "alert_name": "SearchIndexerTimeout",
                "severity": "warning",
                "service": "search-indexer",
                "env": "prod",
                "cluster": "us-east-1",
                "labels": {"node": "worker-node-2"},
                "starts_at": (t0 + timedelta(seconds=2)).isoformat(),
            }
        },
    ]

    result = _simulate_pipeline_in_memory(
        webhooks,
        dependency_edges={("checkout-api", "postgres-primary")},
    )
    assert len(result["incidents"]) == 2
    assert result["alerts"][0]["incident_id"] != result["alerts"][1]["incident_id"]


def test_scenario_4_later_alert_outside_correlation_window_evaluated_separately() -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    webhooks = [
        {
            "payload": {
                "alert_name": "Checkout5xxHigh",
                "severity": "high",
                "service": "checkout-api",
                "env": "prod",
                "cluster": "us-east-1",
                "starts_at": t0.isoformat(),
            }
        },
        {
            "payload": {
                "alert_name": "CheckoutMemorySpike",
                "severity": "critical",
                "service": "checkout-api",
                "env": "prod",
                "cluster": "us-east-1",
                "starts_at": (t0 + timedelta(minutes=60)).isoformat(),
            }
        },
    ]

    result = _simulate_pipeline_in_memory(webhooks, correlation_window_seconds=1800)
    assert len(result["incidents"]) == 2
    assert result["alerts"][0]["incident_id"] != result["alerts"][1]["incident_id"]


def test_scenario_5_repeated_webhook_delivery_creates_no_duplicates() -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    payload = {
        "version": "4",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "PaymentsWorkerCrash",
                    "service": "payments-worker",
                    "instance": "worker-9",
                    "severity": "critical",
                },
                "startsAt": t0.isoformat(),
            }
        ],
    }

    # Case A: HTTP Idempotency-Key retries
    idem_cache: dict[str, dict] = {}
    res_idem = _simulate_pipeline_in_memory(
        [
            {"idempotency_key": "delivery-42", "payload": payload},
            {"idempotency_key": "delivery-42", "payload": payload},
            {"idempotency_key": "delivery-42", "payload": payload},
        ],
        seen_idempotency_keys=idem_cache,
    )
    assert len(res_idem["incidents"]) == 1
    assert len(res_idem["alerts"]) == 1
    assert res_idem["alerts"][0]["occurrence_count"] == 1

    # Case B: Repeated webhook deliveries without Idempotency-Key
    res_repeat = _simulate_pipeline_in_memory(
        [{"payload": payload}, {"payload": payload}, {"payload": payload}]
    )
    assert len(res_repeat["incidents"]) == 1
    assert len(res_repeat["alerts"]) == 1
    assert res_repeat["alerts"][0]["occurrence_count"] == 3
    assert res_repeat["alerts"][0]["duplicate_count"] == 2
