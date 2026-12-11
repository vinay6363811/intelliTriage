"""Deterministic HTTP webhook, algorithm accuracy, and WebSocket latency benchmark script."""

import asyncio
import statistics
import time
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import httpx
from fastapi import Request
from fastapi.testclient import TestClient

from app.api.deps import verify_webhook_request
from app.core.ws_manager import ws_manager
from app.db.session import get_db
from app.main import app
from app.schemas.webhook import IngestAlertOutcome, IngestSummaryResponse
from app.services.alert_adapters import adapt_webhook_payload
from app.services.correlation_service import IncidentCandidate, select_correlated_incident
from app.services.deduplication_service import (
    compute_dedup_key,
    evaluate_dedup_decision,
    infer_alert_type,
)


def _generate_controlled_workloads(total_alerts: int) -> dict:
    """Create deterministic alert workload with known exact dedup & correlation ground truth."""
    now = datetime.now(UTC)
    # 10 alerts per incident: 2 distinct correlated symptoms x 5 hits each (2 unique + 8 duplicates)
    expected_incidents = max(1, total_alerts // 10)
    expected_unique_alerts = expected_incidents * 2
    expected_duplicates = total_alerts - expected_unique_alerts

    payloads: list[dict] = []
    for g in range(expected_incidents):
        svc = f"cluster-svc-{g}"
        env = "prod"
        cluster = f"cluster-{g}"
        host = f"host-{g}"

        for sym_idx, alertname in enumerate([f"HighCPU_{g}", f"MemorySpike_{g}"]):
            for rep in range(5):
                payloads.append(
                    {
                        "version": "4",
                        "status": "firing",
                        "alerts": [
                            {
                                "status": "firing",
                                "labels": {
                                    "alertname": alertname,
                                    "severity": "critical" if sym_idx == 0 else "high",
                                    "service": svc,
                                    "env": env,
                                    "cluster": cluster,
                                    "instance": host,
                                    "prometheus_replica": f"prom-{rep}",
                                },
                                "annotations": {"summary": f"{alertname} on {svc}"},
                                "startsAt": (now + timedelta(seconds=rep * 2 + sym_idx)).isoformat(),
                            }
                        ],
                    }
                )

    return {
        "payloads": payloads[:total_alerts],
        "expected_unique_alerts": expected_unique_alerts,
        "expected_duplicates": expected_duplicates,
        "expected_incidents": expected_incidents,
    }


def benchmark_algorithm_workload(total_alerts: int) -> dict:
    """Run real adapter, deduplication, and correlation logic and compute accuracy & speed."""
    data = _generate_controlled_workloads(total_alerts)
    payloads = data["payloads"]

    alerts_store: list[dict] = []
    incidents_store: list[dict] = []
    latencies_ms: list[float] = []
    unique_count = 0
    duplicate_count = 0
    errors = 0

    t0_all = time.perf_counter()
    for p in payloads:
        t0 = time.perf_counter()
        try:
            batch = adapt_webhook_payload(p)
            for norm in batch.alerts:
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
                    incoming_time=norm.starts_at,
                    dedup_window_seconds=3600,
                )
                if decision.action == "duplicate" and active is not None:
                    duplicate_count += 1
                    active["occurrence_count"] += 1
                    active["last_seen_at"] = norm.starts_at
                else:
                    unique_count += 1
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
                    ]
                    corr = select_correlated_incident(
                        labels=norm.labels,
                        alert_type=alert_type,
                        incoming_time=norm.starts_at,
                        open_incidents=open_candidates,
                        dependency_edges=set(),
                        rules=[],
                        default_window_seconds=1800,
                    )
                    if corr.incident_id is None:
                        inc_id = uuid.uuid4()
                        incidents_store.append(
                            {
                                "id": inc_id,
                                "correlation_key": corr.decision.correlation_key,
                                "service_slug": norm.labels.get("service"),
                                "env": norm.labels.get("env", "default"),
                                "cluster": norm.labels.get("cluster", "default"),
                                "infra_host": norm.labels.get("instance"),
                                "last_alert_at": norm.starts_at,
                            }
                        )
                    else:
                        for inc in incidents_store:
                            if inc["id"] == corr.incident_id:
                                inc["last_alert_at"] = norm.starts_at
                                break
                    alerts_store.append(
                        {
                            "dedup_key": d_key,
                            "status": "firing",
                            "occurrence_count": 1,
                            "last_seen_at": norm.starts_at,
                        }
                    )
        except Exception:
            errors += 1
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

    total_sec = time.perf_counter() - t0_all
    actual_incidents = len(incidents_store)

    dup_accuracy = (
        max(0.0, 1.0 - abs(duplicate_count - data["expected_duplicates"]) / total_alerts) * 100.0
    )
    grouping_accuracy = (
        max(
            0.0,
            1.0 - abs(actual_incidents - data["expected_incidents"]) / max(1, data["expected_incidents"]),
        )
        * 100.0
    )

    sorted_lat = sorted(latencies_ms)
    p95 = sorted_lat[int(0.95 * (len(sorted_lat) - 1))]
    return {
        "workload": total_alerts,
        "duration_ms": round(total_sec * 1000.0, 2),
        "throughput_alerts_per_sec": round(total_alerts / max(total_sec, 1e-6), 1),
        "avg_latency_ms": round(statistics.mean(latencies_ms), 4),
        "p95_latency_ms": round(p95, 4),
        "error_rate_pct": round((errors / total_alerts) * 100.0, 2),
        "expected_unique": data["expected_unique_alerts"],
        "actual_unique": unique_count,
        "expected_duplicates": data["expected_duplicates"],
        "actual_duplicates": duplicate_count,
        "dedup_accuracy_pct": round(dup_accuracy, 2),
        "expected_incidents": data["expected_incidents"],
        "actual_incidents": actual_incidents,
        "grouping_accuracy_pct": round(grouping_accuracy, 2),
    }


async def benchmark_http_webhook_layer(total_requests: int = 100, monkeypatch_persist: bool = True) -> dict:
    """Measure FastAPI POST /api/v1/alerts/webhook HTTP + Pydantic + Adapter throughput."""
    async def _fake_db():
        yield AsyncMock()

    async def _raw_body(request: Request) -> bytes:
        return await request.body()

    async def _fast_ingest(_db, batch, **_kwargs):
        return (
            IngestSummaryResponse(
                received=len(batch.alerts),
                source=batch.source,
                created_incidents=0,
                attached_alerts=0,
                deduplicated_alerts=len(batch.alerts),
                resolved_alerts=0,
                suppressed_alerts=0,
                noop_alerts=0,
                outcomes=[
                    IngestAlertOutcome(
                        alert_id=uuid.uuid4(),
                        incident_id=uuid.uuid4(),
                        dedup_key="bench",
                        correlation_key="bench",
                        outcome="deduplicated",
                    )
                    for _ in batch.alerts
                ],
            ),
            [],
            200,
        )

    import app.api.v1.webhooks as wh_mod

    orig_ingest = wh_mod.ingest_normalized_batch
    if monkeypatch_persist:
        wh_mod.ingest_normalized_batch = _fast_ingest  # type: ignore[assignment]

    app.dependency_overrides[get_db] = _fake_db
    app.dependency_overrides[verify_webhook_request] = _raw_body

    payload = _generate_controlled_workloads(total_requests)["payloads"]
    latencies_ms: list[float] = []
    failures = 0
    first_error: str | None = None

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://localhost",
        ) as client:
            t0_all = time.perf_counter()
            for item in payload:
                t0 = time.perf_counter()
                res = await client.post("/api/v1/alerts/webhook", json=item)
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                if res.status_code not in (200, 201):
                    failures += 1
                    if first_error is None:
                        first_error = f"HTTP {res.status_code}: {res.text[:200]}"
            total_sec = time.perf_counter() - t0_all
    finally:
        wh_mod.ingest_normalized_batch = orig_ingest
        app.dependency_overrides.clear()

    sorted_lat = sorted(latencies_ms)
    return {
        "http_requests": len(payload),
        "duration_ms": round(total_sec * 1000.0, 2),
        "http_throughput_req_per_sec": round(len(payload) / max(total_sec, 1e-6), 1),
        "avg_http_latency_ms": round(statistics.mean(latencies_ms), 3),
        "p95_http_latency_ms": round(sorted_lat[int(0.95 * (len(sorted_lat) - 1))], 3),
        "error_rate_pct": round((failures / max(1, len(payload))) * 100.0, 2),
        "first_error": first_error,
    }


def benchmark_websocket_latency(num_events: int = 50) -> dict:
    """Measure real FastAPI WebSocket fan-out latency across connected clients."""
    client = TestClient(app)
    uid = uuid.uuid4()
    latencies_ms: list[float] = []

    t_loop = asyncio.new_event_loop()
    ticket, _ = t_loop.run_until_complete(ws_manager.issue_ticket(uid, "admin"))

    with client.websocket_connect(f"/api/v1/ws/incidents?ticket={ticket}") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "system.connected"

        for i in range(num_events):
            t_start = time.perf_counter()
            t_loop.run_until_complete(
                ws_manager.broadcast_event(
                    {
                        "event_id": str(uuid.uuid4()),
                        "type": "incident.updated",
                        "timestamp": datetime.now(UTC).isoformat(),
                        "payload": {"seq": i, "severity": "P1"},
                    }
                )
            )
            msg = ws.receive_json()
            assert msg["payload"]["seq"] == i
            latencies_ms.append((time.perf_counter() - t_start) * 1000.0)
    t_loop.close()

    sorted_lat = sorted(latencies_ms)
    return {
        "events_sent": num_events,
        "avg_ws_latency_ms": round(statistics.mean(latencies_ms), 3),
        "p95_ws_latency_ms": round(sorted_lat[int(0.95 * (len(sorted_lat) - 1))], 3),
        "max_ws_latency_ms": round(max(latencies_ms), 3),
    }


async def _main_async() -> None:
    print("=== ALGORITHM & ACCURACY BENCHMARKS ===")
    for size in (100, 1000, 2500):
        print(benchmark_algorithm_workload(size))

    print("\n=== FASTAPI HTTP WEBHOOK ROUTE BENCHMARK (WITHOUT POSTGRES DISK I/O) ===")
    for size in (100, 1000, 2500):
        print(await benchmark_http_webhook_layer(size))


if __name__ == "__main__":
    asyncio.run(_main_async())
    print("\n=== REAL WEBSOCKET DISPATCH LATENCY BENCHMARK ===")
    print(benchmark_websocket_latency(50))
