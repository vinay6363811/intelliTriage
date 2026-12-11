# IntelliTriage Phase 10 Test, Audit & Performance Report

This document summarizes the automated suites, live PostgreSQL 16 verification, Docker and Nginx validation, database backup/recovery verification, controlled benchmarks, and honest remaining limitations for **IntelliTriage**.

---

## 1. Automated Verification Summary

| Suite / Tool | Command | Observed Result | Scope & Notes |
| --- | --- | --- | --- |
| **Backend Linter (`ruff`)** | `ruff check app tests` | `All checks passed!` (exit `0`) | Full `backend/app` and `backend/tests` |
| **Backend Typecheck (`mypy`)** | `mypy app` | `Success: no issues found in 62 source files` | Strict package typing |
| **Backend Unit & Security Suites** | `pytest -m "not postgres" -v` | `84 passed` (deselecting `13` Postgres tests) | Auth, RBAC, webhooks, HMAC, SSRF, dedup/corr, WS, push, Slack, CLI |
| **PostgreSQL 16 Integration Suite** | `pytest -m postgres -v` | `13 passed` (exit `0`) | Live advisory locks, concurrent dedup, partial unique index, `LISTEN/NOTIFY` |
| **Combined Backend Suite** | `pytest -v` | `97 passed, 1 warning` (exit `0`) | Full unit + PostgreSQL integration suite |
| **Backend Supply-Chain Audit** | `pip-audit` | `No known vulnerabilities found` (`65` packages) | Python environment |
| **Alembic Migrations** | `alembic upgrade head` & `--sql` | `0005_push_preferences (head)` | Tested live on empty `intellitriage_test` DB + offline SQL up/down |
| **Frontend Typecheck (`tsc`)** | `npm run typecheck` | Exit `0` | `tsc -b --noEmit` across React 19 + TS |
| **Frontend Vitest Suite** | `npm run test` | `12 files / 34 tests passed` | All 10 UI pages, PWA/SW registration, offline/online, RBAC UI guards |
| **Frontend Production Build** | `npm run build` | Exit `0`, `dist/sw.js` (`10` precached entries) | Zero secret strings in compiled `dist/assets/*.js` |
| **Frontend Dependency Audit** | `npm audit --omit=dev` | `0` runtime/production vulnerabilities | `9` moderate dev/build-tooling advisories in Vite/Vitest chain |
| **Browser CDP (`chrome.exe`)** | `python scripts/verify_browsers_pwa.py` | Pass (`swRegs=1`, `display=standalone`) | Desktop `1440x900` + Pixel 8 `390x844` offline fallback (`/offline.html`) |

---

## 2. Docker, Nginx, Backup & Role Separation Verification

| Verification Check | Observed Result |
| --- | --- |
| **Compose Config Validation (`dev` & `prod`)** | `docker compose -f infra/docker-compose.yml config -q` -> `0`; prod override `config -q` -> `0` |
| **Docker Image Builds** | `infra-backend:latest` and `infra-frontend:latest` built cleanly (exit `0`) |
| **Container Non-Root & Secret Hygiene** | `infra-backend:latest` runs as `uid=999(appuser) gid=999(appgroup)`; zero `.env`/`.pem`/`.key` files packaged |
| **Nginx Dev & TLS Prod Validation** | `nginx -t` succeeded on both `infra/nginx/nginx.conf` and `infra/nginx/nginx.prod.conf` (`listen 443 ssl; http2 on;`) |
| **3-Tier Container Proxy Flow** | Ephemeral `nginx -> (frontend + backend) -> postgres` Docker bridge run passed (`/health/ready` ok/connected, `/api/v1/incidents` `401`, `/sw.js` `no-store`, `/offline.html` `200`, `X-Frame-Options: DENY`) |
| **PostgreSQL Backup & Restore Cycle** | Live `pg_dump -Fc` (`65.9K`) restored cleanly into isolated `intellitriage_restore_test` (`23` tables, `alembic_version = 0005_push_preferences`) |
| **Least-Privilege Application Role** | Applied `backend/scripts/init_db_roles.sql`; verified `intellitriage_app` can execute DML `SELECT` while `CREATE TABLE` is denied (`permission denied for schema public`) |

---

## 3. Live 13-Step PostgreSQL E2E Verification (`verify_phase10_e2e.py`)

Executed against an ephemeral live Uvicorn server (`http://127.0.0.1`) wired to `postgres:16-alpine` (`intellitriage_test`, freshly migrated from empty schema to `0005_push_preferences`):

1. **Admin Login & RBAC Enforcement:** Admin login succeeded; unauthenticated `POST /api/v1/alerts/webhook` returned `401`; `viewer` user received `403` attempting `POST /api/v1/incidents/{id}/acknowledge`.
2. **Real-Time WebSocket Ticket + Heartbeat:** `POST /api/v1/auth/ws-ticket` -> authenticated `/api/v1/ws/incidents` handshake (`system.connected`, `"ping"`/`"pong"`, `{"type":"ping"}`/`system.pong`).
3. **Single Alert + Live `LISTEN/NOTIFY`:** Critical alert on `postgres-primary` created P1 incident (`201`) and delivered WebSocket `incident.created` in **`106.82 ms`** end-to-end.
4. **Replica-Agnostic Deduplication:** `10` repeat alerts alternating `prometheus_replica="prom-0"` and `"prom-1"` deduplicated in place (`occurrence_count = 11`).
5. **Service-Dependency Correlation & Root Cause:** Related warning alert on `checkout-api` attached automatically to the `postgres-primary` incident (`created_incidents=0`, `attached_alerts=1`, top RCA hypothesis `Cascading Dependency Impact (checkout-api<->postgres-primary)`, confidence `0.88`), while an unrelated `payments-worker` (`staging` / `eu-west-1`) alert stayed in a separate incident.
6. **Incident Acknowledge, Reconnect & Resolve:** Admin `acknowledge` -> `incident.acknowledged` over WS; intentional WS close & fresh-ticket reconnect -> `resolve` -> `incident.resolved` over WS.
7. **Simulator, Integrations & Push Lifecycle:** Simulator endpoint (`3` repeats -> `2` deduplicated), Slack SSRF block (`http://127.0.0.1:8080/steal` rejected `400`/`422`), Slack Block Kit `simulate` preview (`mode="simulated"`), Web Push SSRF block (`422`), and Push subscription `POST` / `PATCH` / `DELETE` verified.

---

## 4. Controlled Performance Benchmarks

### A. Live PostgreSQL-Backed HTTP API & Workload Benchmarks (`verify_phase10_e2e.py`)

| Benchmark | Measured Result |
| --- | --- |
| `GET /health/ready` (`20` reqs) | Avg **`9.62 ms`** / p95 **`10.69 ms`** |
| `GET /api/v1/analytics/summary` (`20` reqs) | Avg **`50.03 ms`** / p95 **`79.20 ms`** |
| `GET /api/v1/incidents` (`20` reqs) | Avg **`16.09 ms`** / p95 **`21.32 ms`** |
| `GET /api/v1/alerts` (`20` reqs) | Avg **`14.88 ms`** / p95 **`17.38 ms`** |
| **Controlled 100-Alert PostgreSQL Batch (`10 × 10` alerts)** | **`1,382.42 ms`** total (**`72.3 alerts/sec`**), batch avg **`138.12 ms`**, p95 **`151.37 ms`**, **`0`** errors |
| **Concurrent `10x` Duplicate Burst (`asyncio.gather`)** | **`558.65 ms`** total, **`1`** incident, **`9`** dedup updates, final `occurrence_count = 10`, **`0`** errors |

### B. Algorithm, Route-Layer & ASGI WebSocket Benchmarks (`scripts/run_performance_benchmark.py`)

| Layer / Workload | Duration | Throughput | Avg / p95 Latency | Error Rate | Dedup / Grouping Accuracy |
| --- | --- | --- | --- | --- | --- |
| Algorithm Engine (`100` alerts) | `7.55 ms` | `13,237.0 alerts/s` | `0.0751 ms` / `0.1717 ms` | `0.0%` | `100.0%` / `100.0%` |
| Algorithm Engine (`1,000` alerts) | `118.48 ms` | `8,440.5 alerts/s` | `0.1180 ms` / `0.3724 ms` | `0.0%` | `100.0%` / `100.0%` |
| Algorithm Engine (`2,500` alerts) | `433.50 ms` | `5,767.0 alerts/s` | `0.1729 ms` / `0.6286 ms` | `0.0%` | `100.0%` / `100.0%` |
| HTTP Webhook Route (`100` reqs, DB stubbed) | `468.64 ms` | `213.4 req/s` | `4.685 ms` / `4.621 ms` | `0.0%` | Validates Auth/Pydantic/Adapter |
| HTTP Webhook Route (`1,000` reqs, DB stubbed) | `3,313.12 ms` | `301.8 req/s` | `3.312 ms` / `4.691 ms` | `0.0%` | Validates Auth/Pydantic/Adapter |
| HTTP Webhook Route (`2,500` reqs, DB stubbed) | `7,415.60 ms` | `337.1 req/s` | `2.965 ms` / `4.473 ms` | `0.0%` | Validates Auth/Pydantic/Adapter |
| Real FastAPI WebSocket Dispatch (`50` events) | — | — | `0.475 ms` / `0.913 ms` (max `1.171 ms`) | `0.0%` | Live ASGI WS frame delivery |

---

## 5. Reproduction Commands (Windows PowerShell)

```powershell
# 1. Backend Quality, Security & PostgreSQL Integration Suites
cd backend
.\.venv\Scripts\ruff.exe check app tests
.\.venv\Scripts\mypy.exe app
.\.venv\Scripts\pytest.exe -v

# 2. Controlled Algorithm, HTTP & WebSocket Benchmark
$env:PYTHONPATH = "."
.\.venv\Scripts\python.exe scripts\run_performance_benchmark.py

# 3. Frontend Typecheck, Vitest & Build
cd ..\frontend
npm run typecheck
npm run test
npm run build
```

---

## 6. Known Limitations & Bottlenecks

1. **External Relays & Physical Android Device:** Real external Slack endpoints and third-party push relays (`fcm.googleapis.com` / Apple Push) require live cloud/HTTPS deployment and real endpoints; they are verified safely through simulation, SSRF validation, and browser DevTools inspection rather than external production traffic.
2. **Microsoft Edge Headless Sandbox Constraint:** `chrome.exe` CDP checks passed for desktop and Pixel 8 emulation, whereas `msedge.exe` headless CDP timed out under the Windows evaluation sandbox.
3. **Single-Worker Stateful Caches:** In-memory sliding-window rate limits (`rate_limiter`) and single-use WebSocket ticket maps (`WebSocketManager`) assume `UVICORN_WORKERS=1`. Scaling horizontally requires backing those structures with Redis.
4. **Windows Host Client Quirk:** Local `httpx` / `websockets` verification scripts on Windows should set `trust_env=False` / `proxy=None` so system HTTP proxy settings do not intercept loopback `127.0.0.1` traffic.
