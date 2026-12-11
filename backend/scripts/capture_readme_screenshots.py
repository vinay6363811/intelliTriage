"""Capture authentic headless Chrome UI screenshots of IntelliTriage for README/docs.

Serves the real compiled React/Vite bundle (`frontend/dist`) paired with an in-memory
FastAPI synthetic demo backend (matching `app.cli seed-demo` entities and live WS).
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import uvicorn
import websockets
from fastapi import FastAPI, Request, Response, WebSocket
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

ROOT_DIR = Path(__file__).resolve().parents[2]
DIST_DIR = ROOT_DIR / "frontend" / "dist"
SHOTS_DIR = ROOT_DIR / "docs" / "screenshots"
CHROME_PATH = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")

NOW = datetime.now(UTC)
ADMIN_ID = "11111111-1111-4111-8111-111111111111"
SRE_ID = "22222222-2222-4222-8222-222222222222"
INC1_ID = "aaaa1111-1111-4111-8111-111111111111"
INC2_ID = "bbbb2222-2222-4222-8222-222222222222"
INC3_ID = "cccc3333-3333-4333-8333-333333333333"
INC4_ID = "dddd4444-4444-4444-8444-444444444444"
SVC_CHECKOUT_ID = "eeee1111-1111-4111-8111-111111111111"
SVC_PAYMENTS_ID = "eeee2222-2222-4222-8222-222222222222"
SVC_PG_ID = "eeee3333-3333-4333-8333-333333333333"


def _iso(delta_min: int = 0) -> str:
    return (NOW - timedelta(minutes=delta_min)).isoformat()


DEMO_USER = {
    "id": ADMIN_ID,
    "email": "admin@intellitriage.local",
    "full_name": "Platform Admin (Demo)",
    "role": "admin",
    "is_active": True,
    "timezone": "UTC",
    "last_login_at": _iso(5),
    "created_at": _iso(1440),
}

DEMO_ALERTS_INC1 = [
    {
        "id": "f0011111-1111-4111-8111-111111111111",
        "incident_id": INC1_ID,
        "fingerprint": "a1b2c3d4e5f601",
        "dedup_key": "prometheus:a1b2c3d4e5f601",
        "alert_name": "PostgresConnectionSaturation",
        "status": "firing",
        "severity": "critical",
        "source": "prometheus",
        "labels": {
            "alertname": "PostgresConnectionSaturation",
            "severity": "critical",
            "service": "postgres-primary",
            "env": "prod",
            "cluster": "us-east-1",
            "instance": "pg-primary-01:5432",
        },
        "annotations": {
            "summary": "Active connections hit 196/200 max_connections in prod-us-east-1.",
            "runbook_url": "https://runbooks.example.com/postgres-primary/pool-exhausted",
        },
        "generator_url": None,
        "starts_at": _iso(18),
        "ends_at": None,
        "occurrence_count": 6,
        "duplicate_count": 5,
        "is_flapping": False,
        "first_seen_at": _iso(18),
        "last_seen_at": _iso(2),
    },
    {
        "id": "f0022222-2222-4222-8222-222222222222",
        "incident_id": INC1_ID,
        "fingerprint": "a1b2c3d4e5f602",
        "dedup_key": "prometheus:a1b2c3d4e5f602",
        "alert_name": "Checkout5xxErrorSpike",
        "status": "firing",
        "severity": "critical",
        "source": "prometheus",
        "labels": {
            "alertname": "Checkout5xxErrorSpike",
            "severity": "critical",
            "service": "checkout-api",
            "env": "prod",
            "cluster": "us-east-1",
            "instance": "checkout-api-7f9b:8080",
        },
        "annotations": {
            "summary": "HTTP 503 error rate exceeded 18% across /api/checkout.",
            "runbook_url": "https://runbooks.example.com/checkout-api/5xx-spike",
        },
        "generator_url": None,
        "starts_at": _iso(16),
        "ends_at": None,
        "occurrence_count": 12,
        "duplicate_count": 11,
        "is_flapping": False,
        "first_seen_at": _iso(16),
        "last_seen_at": _iso(1),
    },
    {
        "id": "f0033333-3333-4333-8333-333333333333",
        "incident_id": INC1_ID,
        "fingerprint": "a1b2c3d4e5f603",
        "dedup_key": "prometheus:a1b2c3d4e5f603",
        "alert_name": "CheckoutLatencyP99High",
        "status": "firing",
        "severity": "high",
        "source": "prometheus",
        "labels": {
            "alertname": "CheckoutLatencyP99High",
            "severity": "high",
            "service": "checkout-api",
            "env": "prod",
            "cluster": "us-east-1",
            "instance": "checkout-api-7f9b:8080",
        },
        "annotations": {"summary": "p99 request duration reached 2,420ms (SLO 450ms)."},
        "generator_url": None,
        "starts_at": _iso(15),
        "ends_at": None,
        "occurrence_count": 5,
        "duplicate_count": 4,
        "is_flapping": False,
        "first_seen_at": _iso(15),
        "last_seen_at": _iso(3),
    },
]

DEMO_INCIDENTS = [
    {
        "id": INC1_ID,
        "incident_number": 1001,
        "title": "Checkout 5xx Spike & PostgreSQL Connection Saturation",
        "summary": "Correlated Postgres pool exhaustion (98%) driving checkout-api 503 responses and p99 latency > 2.4s.",
        "correlation_key": "demo:prod:us-east-1:svc=checkout-api:db-sat",
        "status": "investigating",
        "severity": "P1",
        "priority_score": 100,
        "service_id": SVC_CHECKOUT_ID,
        "assigned_to": SRE_ID,
        "acknowledged_by": SRE_ID,
        "resolved_by": None,
        "alert_count": 3,
        "firing_alert_count": 3,
        "first_triggered_at": _iso(18),
        "last_alert_at": _iso(1),
        "acknowledged_at": _iso(14),
        "resolved_at": None,
        "auto_resolve_enabled": True,
        "created_at": _iso(18),
        "updated_at": _iso(1),
    },
    {
        "id": INC2_ID,
        "incident_number": 1002,
        "title": "Payment Gateway Upstream Timeout Outage",
        "summary": "Upstream processor TLS handshake timeouts causing stalled authorizations.",
        "correlation_key": "demo:prod:us-east-1:svc=payment-gateway:timeout",
        "status": "triggered",
        "severity": "P1",
        "priority_score": 95,
        "service_id": SVC_PAYMENTS_ID,
        "assigned_to": None,
        "acknowledged_by": None,
        "resolved_by": None,
        "alert_count": 1,
        "firing_alert_count": 1,
        "first_triggered_at": _iso(6),
        "last_alert_at": _iso(1),
        "acknowledged_at": None,
        "resolved_at": None,
        "auto_resolve_enabled": True,
        "created_at": _iso(6),
        "updated_at": _iso(1),
    },
    {
        "id": INC3_ID,
        "incident_number": 1003,
        "title": "Payments Worker Settlement Queue Backlog",
        "summary": "Async settlement consumer lag exceeding 25,000 queued jobs.",
        "correlation_key": "demo:prod:us-east-1:svc=payments-worker:lag",
        "status": "acknowledged",
        "severity": "P2",
        "priority_score": 75,
        "service_id": SVC_PAYMENTS_ID,
        "assigned_to": SRE_ID,
        "acknowledged_by": SRE_ID,
        "resolved_by": None,
        "alert_count": 1,
        "firing_alert_count": 1,
        "first_triggered_at": _iso(28),
        "last_alert_at": _iso(5),
        "acknowledged_at": _iso(22),
        "resolved_at": None,
        "auto_resolve_enabled": True,
        "created_at": _iso(28),
        "updated_at": _iso(5),
    },
    {
        "id": INC4_ID,
        "incident_number": 1004,
        "title": "Redis Session & Job Cache Eviction Burst",
        "summary": "Transient cache memory pressure cleared after TTL sweep.",
        "correlation_key": "demo:prod:us-east-1:svc=redis-queue:eviction",
        "status": "resolved",
        "severity": "P3",
        "priority_score": 45,
        "service_id": SVC_PG_ID,
        "assigned_to": SRE_ID,
        "acknowledged_by": SRE_ID,
        "resolved_by": SRE_ID,
        "alert_count": 1,
        "firing_alert_count": 0,
        "first_triggered_at": _iso(240),
        "last_alert_at": _iso(195),
        "acknowledged_at": _iso(220),
        "resolved_at": _iso(192),
        "auto_resolve_enabled": True,
        "created_at": _iso(240),
        "updated_at": _iso(192),
    },
]

DEMO_ANALYTICS = {
    "window_hours": 24,
    "total_incidents": 4,
    "open_incidents": 3,
    "critical_incidents": 2,
    "high_incidents": 1,
    "resolved_incidents": 1,
    "mtta_seconds": 285.0,
    "mttr_seconds": 1680.0,
    "total_alerts": 32,
    "unique_alerts": 6,
    "duplicate_alerts": 26,
    "total_alert_events": 32,
    "deduplicated_events": 26,
    "suppressed_events": 2,
    "noise_reduction_ratio": 81.3,
    "incidents_by_severity": [
        {"key": "P1", "count": 2},
        {"key": "P2", "count": 1},
        {"key": "P3", "count": 1},
        {"key": "P4", "count": 0},
    ],
    "top_noisy_alerts": [
        {"key": "Checkout5xxErrorSpike", "count": 12},
        {"key": "PostgresConnectionSaturation", "count": 6},
        {"key": "CheckoutLatencyP99High", "count": 5},
        {"key": "PaymentGatewayTimeout", "count": 4},
    ],
    "service_health": [
        {
            "service_id": SVC_CHECKOUT_ID,
            "slug": "checkout-api",
            "name": "Checkout API",
            "default_severity": "P1",
            "open_incidents": 1,
            "critical_incidents": 1,
            "high_incidents": 0,
            "firing_alerts": 2,
            "health_status": "critical",
        },
        {
            "service_id": SVC_PG_ID,
            "slug": "postgres-primary",
            "name": "PostgreSQL Primary",
            "default_severity": "P1",
            "open_incidents": 1,
            "critical_incidents": 1,
            "high_incidents": 0,
            "firing_alerts": 1,
            "health_status": "critical",
        },
        {
            "service_id": SVC_PAYMENTS_ID,
            "slug": "payment-gateway",
            "name": "Payment Gateway",
            "default_severity": "P1",
            "open_incidents": 2,
            "critical_incidents": 1,
            "high_incidents": 1,
            "firing_alerts": 2,
            "health_status": "degraded",
        },
    ],
    "alert_trends": [
        {"bucket": "18:00", "total_events": 6, "unique_alerts": 2, "duplicate_events": 4},
        {"bucket": "19:00", "total_events": 9, "unique_alerts": 2, "duplicate_events": 7},
        {"bucket": "20:00", "total_events": 17, "unique_alerts": 2, "duplicate_events": 15},
    ],
    "recent_activity": [
        {
            "id": str(uuid.uuid4()),
            "incident_id": INC1_ID,
            "incident_number": 1001,
            "incident_title": DEMO_INCIDENTS[0]["title"],
            "severity": "P1",
            "action": "note_added",
            "actor_type": "user",
            "comment": "Scaled PgBouncer pool limit check; verifying slow checkout query plan.",
            "created_at": _iso(2),
        },
        {
            "id": str(uuid.uuid4()),
            "incident_id": INC2_ID,
            "incident_number": 1002,
            "incident_title": DEMO_INCIDENTS[1]["title"],
            "severity": "P1",
            "action": "incident_created",
            "actor_type": "system",
            "comment": "Correlated PaymentGatewayTimeout burst into P1 incident.",
            "created_at": _iso(6),
        },
    ],
}


def _create_demo_app(state: dict[str, bool]) -> FastAPI:
    api = FastAPI()

    @api.post("/api/v1/auth/refresh")
    async def refresh() -> Response:
        if not state["authenticated"]:
            return JSONResponse({"detail": "Not signed in"}, status_code=401)
        return JSONResponse(
            {
                "access_token": "demo.jwt.token",
                "token_type": "bearer",
                "expires_in": 900,
                "user": DEMO_USER,
            }
        )

    @api.post("/api/v1/auth/ws-ticket")
    async def ws_ticket() -> dict:
        return {"ticket": "demo_ws_ticket_" + uuid.uuid4().hex[:12], "expires_in": 60}

    @api.websocket("/api/v1/ws/incidents")
    async def ws_incidents(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_json(
            {
                "event_id": str(uuid.uuid4()),
                "type": "system.connected",
                "timestamp": _iso(0),
                "payload": {"conn_id": "demo-conn"},
            }
        )
        try:
            while True:
                await asyncio.sleep(15)
                await websocket.send_json(
                    {
                        "event_id": str(uuid.uuid4()),
                        "type": "system.heartbeat",
                        "timestamp": _iso(0),
                        "payload": {},
                    }
                )
        except Exception:
            return

    @api.get("/api/v1/analytics/summary")
    async def analytics_summary() -> dict:
        return DEMO_ANALYTICS

    @api.get("/api/v1/incidents")
    async def list_incidents(request: Request) -> dict:
        status_filter = request.query_params.get("status")
        sev_filter = request.query_params.get("severity")
        allowed_statuses = (
            {s.strip() for s in status_filter.split(",") if s.strip()} if status_filter else None
        )
        allowed_sevs = (
            {s.strip() for s in sev_filter.split(",") if s.strip()} if sev_filter else None
        )
        items = [
            i
            for i in DEMO_INCIDENTS
            if (not allowed_statuses or i["status"] in allowed_statuses)
            and (not allowed_sevs or i["severity"] in allowed_sevs)
        ]
        return {"items": items, "total": len(items), "limit": 50, "offset": 0}

    @api.get("/api/v1/users")
    async def list_users() -> list:
        return [
            DEMO_USER,
            {
                **DEMO_USER,
                "id": SRE_ID,
                "email": "sre.demo@intellitriage.local",
                "full_name": "Maya Patel (SRE Demo)",
                "role": "responder",
            },
        ]

    @api.get("/api/v1/incidents/{inc_id}")
    async def get_incident(inc_id: str) -> dict:
        inc = next((i for i in DEMO_INCIDENTS if i["id"] == inc_id), DEMO_INCIDENTS[0])
        return {
            **inc,
            "alerts": DEMO_ALERTS_INC1 if inc["id"] == INC1_ID else [],
            "timeline_entries": [
                {
                    "id": str(uuid.uuid4()),
                    "incident_id": inc["id"],
                    "actor_user_id": None,
                    "actor_type": "system",
                    "action": "incident_created",
                    "details": {},
                    "comment": "Incident opened from correlated Prometheus Alertmanager alerts.",
                    "created_at": _iso(18),
                },
                {
                    "id": str(uuid.uuid4()),
                    "incident_id": inc["id"],
                    "actor_user_id": SRE_ID,
                    "actor_type": "user",
                    "action": "note_added",
                    "details": {},
                    "comment": "Inspecting PgBouncer active connection saturation and slow queries.",
                    "created_at": _iso(2),
                },
            ],
            "correlation_links": [
                {
                    "alert_id": a["id"],
                    "correlation_reason": "dependency_and_cluster_window",
                    "correlation_score": 95,
                    "linked_at": _iso(16),
                }
                for a in DEMO_ALERTS_INC1
            ],
            "root_cause_hypotheses": [
                {
                    "title": "Upstream Dependency Saturation (postgres-primary -> checkout-api)",
                    "confidence": 0.92,
                    "category": "dependency_saturation",
                    "evidence": [
                        "PostgresConnectionSaturation firing with 6 occurrences on pg-primary-01",
                        "Hard service dependency checkout-api -> postgres-primary active",
                        "Checkout5xxErrorSpike & CheckoutLatencyP99High started 2m later in us-east-1",
                    ],
                    "recommended_action": "Throttle non-critical read queries and raise PgBouncer session pool cap.",
                }
            ],
            "metadata": {"demo": True},
        }

    @api.get("/api/v1/alerts")
    async def list_alerts() -> dict:
        return {"items": DEMO_ALERTS_INC1, "total": len(DEMO_ALERTS_INC1), "limit": 50, "offset": 0}

    @api.get("/api/v1/services")
    async def list_services() -> list:
        return [
            {
                "id": SVC_CHECKOUT_ID,
                "slug": "checkout-api",
                "name": "Checkout API",
                "description": "Core checkout & cart orchestration",
                "owner_team_id": None,
                "escalation_policy_id": None,
                "default_severity": "P1",
                "created_at": _iso(1440),
            },
            {
                "id": SVC_PG_ID,
                "slug": "postgres-primary",
                "name": "PostgreSQL Primary",
                "description": "Primary transactional cluster",
                "owner_team_id": None,
                "escalation_policy_id": None,
                "default_severity": "P1",
                "created_at": _iso(1440),
            },
            {
                "id": SVC_PAYMENTS_ID,
                "slug": "payment-gateway",
                "name": "Payment Gateway",
                "description": "Card processor gateway",
                "owner_team_id": None,
                "escalation_policy_id": None,
                "default_severity": "P1",
                "created_at": _iso(1440),
            },
        ]

    @api.get("/api/v1/api-keys")
    async def list_api_keys() -> list:
        return [
            {
                "id": "99999999-9999-4999-8999-999999999999",
                "name": "Prometheus Alertmanager Demo",
                "key_prefix": "itk_demo_",
                "scopes": ["ingest:alerts"],
                "is_active": True,
                "has_hmac": False,
                "last_used_at": _iso(1),
                "expires_at": None,
                "created_at": _iso(1440),
            }
        ]

    @api.get("/api/v1/integrations/status")
    async def integrations_status() -> dict:
        return {
            "prometheus": {
                "status": "connected",
                "active_api_keys": 1,
                "ingested_alerts": 32,
                "last_received_at": _iso(1),
                "webhook_endpoint": "/api/v1/alerts/webhook",
                "metrics_endpoint": "/metrics",
                "payload_mapping": [],
            },
            "slack": {
                "configured": True,
                "source": "environment",
                "is_enabled": True,
                "channel_name": "#incidents",
                "min_severity": "P2",
                "total_sent": 4,
                "last_sent_at": _iso(2),
            },
        }

    assets_dir = DIST_DIR / "assets"
    icons_dir = DIST_DIR / "icons"
    if assets_dir.exists():
        api.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")
    if icons_dir.exists():
        api.mount("/icons", StaticFiles(directory=str(icons_dir)), name="icons")

    @api.get("/{full_path:path}")
    async def spa_fallback(full_path: str) -> FileResponse:
        candidate = DIST_DIR / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(DIST_DIR / "index.html")

    return api


async def _cdp_call(
    ws: websockets.ClientConnection,
    msg_id: int,
    method: str,
    params: dict | None = None,
    session_id: str | None = None,
) -> dict:
    payload: dict = {"id": msg_id, "method": method}
    if params:
        payload["params"] = params
    if session_id:
        payload["sessionId"] = session_id
    await ws.send(json.dumps(payload))
    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=15.0)
        data = json.loads(raw)
        if data.get("id") == msg_id:
            if "error" in data:
                raise RuntimeError(f"CDP {method} error: {data['error']}")
            return data.get("result", {})


async def _wait_ws_url(user_data_dir: Path) -> str:
    port_file = user_data_dir / "DevToolsActivePort"
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        if port_file.exists():
            lines = port_file.read_text(encoding="utf-8").splitlines()
            if len(lines) >= 2 and lines[0].isdigit():
                port = int(lines[0])
                async with httpx.AsyncClient(timeout=2.0) as client:
                    r = await client.get(f"http://127.0.0.1:{port}/json/version")
                    if r.status_code == 200:
                        return r.json()["webSocketDebuggerUrl"]
        await asyncio.sleep(0.2)
    raise TimeoutError("Chrome DevToolsActivePort timed out")


async def main() -> None:
    if not DIST_DIR.exists():
        raise SystemExit("frontend/dist missing; run npm run build first")
    if not CHROME_PATH.exists():
        raise SystemExit(f"Chrome binary missing at {CHROME_PATH}")

    SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    state = {"authenticated": False}
    api = _create_demo_app(state)

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    config = uvicorn.Config(api, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    await asyncio.sleep(0.8)

    base_url = f"http://localhost:{port}"
    user_data = Path(tempfile.mkdtemp(prefix="it_shots_"))
    proc = subprocess.Popen(
        [
            str(CHROME_PATH),
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--remote-debugging-port=0",
            "--remote-allow-origins=*",
            f"--user-data-dir={user_data}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        ws_url = await _wait_ws_url(user_data)
        async with websockets.connect(ws_url, max_size=16 * 1024 * 1024, proxy=None) as ws:
            mid = 1
            created = await _cdp_call(ws, mid, "Target.createTarget", {"url": "about:blank"})
            mid += 1
            attached = await _cdp_call(
                ws,
                mid,
                "Target.attachToTarget",
                {"targetId": created["targetId"], "flatten": True},
            )
            mid += 1
            sid = attached["sessionId"]
            await _cdp_call(ws, mid, "Page.enable", session_id=sid)
            mid += 1
            await _cdp_call(ws, mid, "Runtime.enable", session_id=sid)
            mid += 1

            async def snap(route: str, filename: str, width: int, height: int, mobile: bool = False) -> None:
                nonlocal mid
                await _cdp_call(
                    ws,
                    mid,
                    "Emulation.setDeviceMetricsOverride",
                    {
                        "width": width,
                        "height": height,
                        "deviceScaleFactor": 2 if mobile else 1,
                        "mobile": mobile,
                    },
                    session_id=sid,
                )
                mid += 1
                await _cdp_call(ws, mid, "Page.navigate", {"url": f"{base_url}{route}"}, session_id=sid)
                mid += 1
                await asyncio.sleep(2.4)
                body_check = await _cdp_call(
                    ws,
                    mid,
                    "Runtime.evaluate",
                    {
                        "returnByValue": True,
                        "expression": "({ len: document.body.innerText.trim().length, text: document.body.innerText.trim().slice(0, 140) })",
                    },
                    session_id=sid,
                )
                mid += 1
                print(f"Page {route} render check: {body_check.get('result', {}).get('value')}")
                res = await _cdp_call(ws, mid, "Page.captureScreenshot", {"format": "png"}, session_id=sid)
                mid += 1
                out_file = SHOTS_DIR / filename
                out_file.write_bytes(base64.b64decode(res["data"]))
                print(f"Saved screenshot: {out_file} ({out_file.stat().st_size} bytes)")

            # 1. Login page (unauthenticated)
            await snap("/login", "01-login.png", 1440, 900)

            # 2-5. Authenticated demo views (matching seed-demo entities)
            state["authenticated"] = True
            await snap("/dashboard", "02-overview-dashboard.png", 1440, 900)
            await snap(f"/incidents/{INC1_ID}", "03-incident-detail.png", 1440, 900)
            await snap("/simulator", "04-alert-simulator.png", 1440, 900)
            await snap("/incidents", "05-mobile-pwa.png", 390, 844, mobile=True)
    finally:
        server.should_exit = True
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
        shutil.rmtree(user_data, ignore_errors=True)


if __name__ == "__main__":
    os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
    asyncio.run(main())
