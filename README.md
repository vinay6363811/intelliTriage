# IntelliTriage — Alert Deduplication, Incident Correlation & Triage Platform

IntelliTriage is a full-stack DevOps incident engineering platform built for Prometheus alert ingestion, real-time noise reduction, root-cause incident correlation, Slack/Web Push notifications, and cross-platform PC & Android Progressive Web App (PWA) response.

> **Status & Scope Notice:** IntelliTriage is an original, pilot-ready engineering platform validated across unit tests, API integration tests, Workbox PWA builds, and headless Google Chrome checks. Live Docker Compose / PostgreSQL 16 execution, desktop Microsoft Edge CDP, physical Android hardware, and external Slack/FCM endpoints require a live host stack and are documented honestly under **Testing Results** and **Known Limitations**.

---

## Key Capabilities
- **Unified Webhook Ingestion (`POST /api/v1/alerts/webhook`):** Normalizes Prometheus Alertmanager v4 and generic JSON alerts with scoped Bearer API keys, optional HMAC-SHA256 replay checks, CIDR filtering, sliding-window rate limits, active Silence Rule evaluation, and `Idempotency-Key` SHA-256 retry safety.
- **Zero-Race Alert Deduplication:** Canonical SHA-256 label fingerprinting (`DEDUP_IGNORED_LABELS` strips noisy replica labels), PostgreSQL `pg_advisory_xact_lock`, and partial unique active-alert indexing (`uq_alerts_active_dedup_key`) collapse repeat alert storms in place while appending every webhook hit to `alert_events`.
- **Multi-Signal Incident Correlation:** Groups related alerts using priority-ordered `CorrelationRule` label matchers, cluster/service affinity, infrastructure host matching, registered `ServiceDependency` edges, and sliding time windows—without falsely merging unrelated concurrent outages.
- **Triage & Root-Cause Analysis (RCA):** Synthesizes candidate root-cause hypotheses (`build_root_cause_hypotheses`), enforces incident state transitions (`triggered -> acknowledged -> investigating -> resolved`), records immutable `incident_timeline` entries, and supports splitting or merging correlated alerts.
- **Real-Time Multi-Device Sync:** Exchanges JWTs for single-use WebSocket tickets (`POST /api/v1/auth/ws-ticket`), fans out post-commit deltas over PostgreSQL `LISTEN/NOTIFY`, and maintains automatic reconnects and stale-connection heartbeats across PC and mobile sessions.
- **Cross-Platform PWA & Notifications:** React 19 + Workbox (`src/sw.ts`) supports Desktop Chrome/Edge and Android installation, explicit online/offline status indicators, safe static precaching (`NetworkOnly` for all `/api/*` routes so tokens/incidents are never cached offline), `/offline.html` fallback, automatic app-update prompts, VAPID Web Push with severity preferences, and deduplicated Slack Block Kit webhooks.
- **Enterprise RBAC & Security:** Argon2id password hashing, password strength validation, memory-only JWT access tokens + rotating `HttpOnly` refresh cookies with reuse detection, 3-tier RBAC (`admin`, `responder`, `viewer`), trusted-proxy IP parsing, ReDoS regex validation, secret-scrubbed 422/500 responses, and security audit logging.

---

## Technology Stack & Rationale

| Layer | Technology | Why It Was Chosen |
| --- | --- | --- |
| **Frontend** | React 19, TypeScript, Vite 6, Tailwind CSS v4 | Strong typing across API schemas, responsive dark DevOps console, fast production bundling. |
| **State & Offline PWA** | TanStack Query v5, Zustand, `vite-plugin-pwa` (Workbox InjectManifest) | Keeps JWTs and simulator API keys strictly in memory (Zustand), enforces `NetworkOnly` on `/api/*` so secrets/incidents are never cached offline, handles SW updates & VAPID push notifications. |
| **Backend API** | Python 3.12+, FastAPI, Pydantic v2 | Async request/WebSocket handling, strict schema validation, native OpenAPI docs (`/docs`). |
| **Database** | PostgreSQL 16, SQLAlchemy 2 (Async), Alembic | JSONB + GIN indexing for arbitrary Prometheus labels, partial unique indexes, `pg_advisory_xact_lock`, and `LISTEN/NOTIFY` multi-worker pub/sub. |
| **Security & Messaging** | `argon2-cffi`, PyJWT, Cryptography (Fernet), `pywebpush`, `httpx` | Modern password hashing, symmetric secret encryption for Slack/HMAC keys, and standards-compliant ECDSA P-256 Web Push. |
| **Packaging & Ops** | Docker Compose, Nginx 1.27, Prometheus, Alertmanager, GitHub Actions CI | Reproducible container topology with internal DB isolation, TLS termination, WS upgrade proxying, and automated CI gates. |

---

## System Architecture

```mermaid
flowchart LR
    Prom["Prometheus + Alertmanager"] -->|"POST /api/v1/alerts/webhook (Bearer Key + HMAC)"| Nginx["Nginx Reverse Proxy (HTTPS / WSS)"]
    Client["Desktop & Android PWA (React + Workbox SW)"] <-->|"HTTPS REST + WSS /api/v1/ws/incidents"| Nginx

    Nginx --> FastAPI["FastAPI Application"]
    FastAPI --> Ingest["Adapter, Auth & Idempotency Layer"]
    Ingest --> Engine["Dedup & Dependency Correlation Engine"]
    Engine -->|"pg_advisory_xact_lock + Transactions"| PG["PostgreSQL 16 (Private Network Only)"]

    Engine -->|"Post-Commit NOTIFY"| Bus["PostgreSQL LISTEN/NOTIFY Event Bus"]
    Bus --> WS["WebSocketManager Ticket Auth & Broadcast"]
    WS --> Nginx

    FastAPI -->|"BackgroundTasks (New Session)"| Slack["Slack Block Kit Webhooks (Deduplicated)"]
    FastAPI -->|"BackgroundTasks (VAPID ECDSA)"| Push["Web Push Delivery (Desktop & Android)"]
```

---

## Database ER Diagram

```mermaid
erDiagram
    users ||--o{ refresh_tokens : holds
    users ||--o{ team_members : joins
    teams ||--o{ team_members : contains
    teams ||--o{ services : owns
    escalation_policies ||--o{ escalation_steps : defines
    escalation_policies ||--o{ services : escalates

    services ||--o{ service_dependencies : upstream_or_downstream
    services ||--o{ incidents : affects
    services ||--o{ correlation_rules : targets

    incidents ||--o{ incident_timeline : records
    incidents ||--o{ incident_alerts : links
    incidents ||--o{ alerts : aggregates
    incidents ||--o{ notification_logs : triggers

    alerts ||--o{ alert_events : audits
    alerts ||--o{ incident_alerts : explained_by

    users ||--o{ push_subscriptions : registers
    users ||--o{ api_keys : provisions
    users ||--o{ silence_rules : creates
    users ||--o{ audit_logs : performs
```

Core supporting tables: `webhook_deliveries` (`idempotency_key` + `payload_sha256`), `integration_configs` (Fernet-encrypted Slack settings), and `foundation_checks`.

---

## UI Screenshots

> Captured cleanly from the compiled React production bundle (`frontend/dist`) in headless Google Chrome (`1440×900` desktop & `390×844` Pixel 8 mobile) using synthetic demonstration telemetry (`python -m app.cli seed-demo`).

| Overview Dashboard & KPIs (`1440×900`) | Incident Details & Root-Cause Analysis (`1440×900`) |
| --- | --- |
| ![Overview Dashboard](docs/screenshots/02-overview-dashboard.png) | ![Incident Detail View](docs/screenshots/03-incident-detail.png) |

| Alert Simulator (`1440×900`) | Authentication Console (`1440×900`) | Mobile Android PWA Viewport (`390×844`) |
| --- | --- | --- |
| ![Alert Simulator](docs/screenshots/04-alert-simulator.png) | ![Login Console](docs/screenshots/01-login.png) | ![Mobile Incident Queue](docs/screenshots/05-mobile-pwa.png) |

---

## Setup Instructions

### Option 1 — Complete Stack with Docker Compose (Recommended for Demo)
```bash
cp .env.example .env
# Optional: generate VAPID keys for live Web Push and paste into .env
cd backend && uv run python -m app.cli generate-vapid && cd ..

docker compose -f infra/docker-compose.yml up -d --build
```
- **App URL (via Nginx):** `http://localhost` (or Direct Backend `:8000` / Prometheus `:9090` / Alertmanager `:9093` on loopback)
- Backend startup automatically executes `alembic upgrade head` and `python -m app.cli seed-demo` (`RUN_DEMO_SEED=true` in dev Compose).
- **Production / Pilot Override (TLS + Private Internal PostgreSQL):** See [docs/deployment-guide.md](docs/deployment-guide.md) and [infra/docker-compose.prod.yml](infra/docker-compose.prod.yml).

### Option 2 — Local Development (PostgreSQL Docker + Python + Vite)
```bash
cp .env.example .env
docker compose -f infra/docker-compose.yml up -d postgres prometheus alertmanager

# Backend
cd backend
uv sync
uv run alembic upgrade head
uv run python -m app.cli seed-demo
uv run uvicorn app.main:app --reload --port 8000

# Frontend (new terminal)
cd frontend
npm install
npm run dev
```
Open `http://localhost:5173`. Synthetic demo accounts created by `seed-demo` (`admin`, `responder`, `viewer`) are documented in [docs/company-demo-and-pilot-guide.md](docs/company-demo-and-pilot-guide.md). **Rotate all passwords and secrets before deploying outside localhost.**

---

## API Summary

Interactive Swagger UI is enabled automatically in development/staging at `GET /docs` (disabled in `APP_ENV=production`). Full webhook schemas are documented in [docs/webhook-api.md](docs/webhook-api.md).

| Area | Endpoint(s) | Auth / Role |
| --- | --- | --- |
| **Health & Metrics** | `GET /health/live`, `GET /health/ready`, `POST /health/db-test`, `GET /metrics` | `/live` & `/ready` public; `/db-test` admin; `/metrics` protected in prod |
| **Auth & Sessions** | `POST /api/v1/auth/login`, `/refresh`, `/logout`, `/change-password`, `/ws-ticket`, `GET /me` | Public login/refresh; JWT for rest |
| **Alert Ingestion & Explorer** | `POST /api/v1/alerts/webhook` *(+ `/webhooks/prometheus`)*, `GET /api/v1/alerts`, `GET /alerts/{id}/events` | Scoped `ApiKey` (+ optional HMAC) for webhook; JWT for reads |
| **Incidents & Triage** | `GET /api/v1/incidents`, `/{id}`, `POST /acknowledge`, `/investigate`, `/resolve`, `/reopen`, `/comments`, `/assign`, `/split`, `/merge` | `viewer` read; `admin` / `responder` write |
| **Rules, Silences & Topology** | `/api/v1/correlation-rules` *(+ `/dry-run`)*, `/api/v1/silences`, `/api/v1/services` *(+ `/dependencies`)* | `viewer` read; `admin` / `responder` manage rules/silences |
| **Simulator & Integrations** | `GET /api/v1/integrations/status`, `PUT /slack`, `POST /slack/test`, `POST /webhooks/simulate` | `admin` / `responder` |
| **PWA Web Push** | `GET /api/v1/push/vapid-public-key`, `POST/PATCH/DELETE /api/v1/push/subscriptions`, `POST /test` | Authenticated user (strict per-user ownership) |
| **Security Admin & Analytics** | `/api/v1/users`, `/teams`, `/api-keys`, `/audit-logs`, `GET /api/v1/analytics/summary` | `admin` for users/keys/audit logs |
| **Real-Time Stream** | `WS / WSS /api/v1/ws/incidents?ticket=...` | Single-use short-lived WS ticket |

---

## Documentation Index

- [Architecture & Database Schema Overview](docs/architecture-and-schema.md) — End-to-end component topology, PostgreSQL 16 schema tables, migrations `0001`–`0005`, and API endpoints.
- [Webhook Ingestion API](docs/webhook-api.md) — `POST /api/v1/alerts/webhook` headers, Alertmanager v4 & generic schemas, HMAC replay rules.
- [Deduplication & Incident Correlation](docs/dedup-and-correlation.md) — SHA-256 fingerprinting, advisory locking, and time-window/dependency correlation.
- [WebSocket Real-Time Architecture](docs/websocket-architecture.md) — Short-lived single-use tickets, PostgreSQL `LISTEN/NOTIFY`, and reconnect behavior.
- [Integrations & Simulator Guide](docs/integrations.md) — Alert Simulator, Prometheus Alertmanager setup, and Slack Block Kit webhooks.
- [PWA Installation & Push Guide](docs/pwa-installation.md) — Desktop Chrome/Edge & Android Chrome setup, `/offline.html` fallback, and ECDSA VAPID push.
- [Security & User Management](docs/security-and-user-management.md) — Argon2id/JWT auth, RBAC matrix, HMAC/SSRF controls, and least-privilege DB roles.
- [Docker Deployment & PowerShell Troubleshooting](docs/deployment-guide.md) — Dev & TLS production Compose topology, backups/restores, Windows PowerShell setup, and troubleshooting.
- [Test & Performance Report](docs/test-and-performance-report.md) — Automated unit/PostgreSQL/frontend suites, live E2E checks, and controlled benchmarks.
- [Company Demo & Pilot Guide](docs/company-demo-and-pilot-guide.md) — Synthetic demo data seeding, 13-step walkthrough, and pilot checklist.

---

## Testing & Verification Summary

See complete tables, live PostgreSQL timings, and reproduction commands in [docs/test-and-performance-report.md](docs/test-and-performance-report.md).

- **Backend (`ruff` + `mypy` + `pytest`):** `ruff` & `mypy` (`62` source files) pass with 0 issues; **97 backend tests pass** (`84` isolated unit/API/security tests + `13` live PostgreSQL 16 integration tests via `pytest -m postgres`). `alembic upgrade head` & offline SQL checks verified through `0005_push_preferences`.
- **Frontend (`tsc` + `vitest` + `vite build`):** `tsc -b --noEmit` exits `0`, **34 Vitest tests across 12 files pass**, `vite build` compiles `dist/sw.js` (`10` precached entries) with `0` secret strings leaked into JS artifacts, and `npm audit --omit=dev` reports `0` production vulnerabilities.
- **Docker, Nginx & DB Recovery:** `docker compose` dev and prod override configs validate cleanly; non-root `infra-backend:latest` (`uid=999 appuser`) and `infra-frontend:latest` images build with 0 embedded secrets; `nginx -t` validates both `nginx.conf` and `nginx.prod.conf`; live `pg_dump`/`pg_restore` and `init_db_roles.sql` (`intellitriage_app` DML-only) verified against PostgreSQL 16.
- **Live E2E & Controlled Benchmarks:** 13-step E2E workflow verified against live Uvicorn + PostgreSQL (`106.82 ms` Postgres `NOTIFY`->WebSocket latency, `72.3 alerts/sec` on 100-alert PostgreSQL batch, `10/10` concurrent duplicate burst collapsed to `occurrence_count=10`); synthetic `run_performance_benchmark.py` achieves `100.0%` dedup and grouping accuracy across `100` / `1,000` / `2,500` alerts (`0.0%` HTTP errors).

---

## Known Limitations

1. **External Integrations & Mobile Device Hardware:** Real Slack (`hooks.slack.com`) webhooks and third-party Web Push relays (`fcm.googleapis.com`, etc.) were not invoked against external company credentials or physical Android hardware; they were verified using built-in simulation, SSRF boundary tests, and local browser tooling.
2. **Headless Edge Sandbox Timeout:** Desktop Chrome CDP installation/offline checks executed cleanly, whereas `msedge.exe` headless CDP timed out inside the Windows sandbox; Microsoft Edge install UX relies on Chromium shared manifest/SW compatibility until verified manually outside the sandbox.
3. **Host TLS & Single-Worker Stateful Internals:** Production Compose requires operator-provided TLS certificates in `infra/nginx/certs/`, and the default single Uvicorn worker holds in-memory sliding-window rate-limit buckets / WS ticket caches (use Redis before scaling beyond 1 API replica).
3. **Single-Worker In-Memory WS Ticket & Rate Limit Store:** `UVICORN_WORKERS=1` is configured in Compose so `WebSocketManager` single-use tickets and `SlidingWindowRateLimiter` remain consistent in process memory; multi-container horizontal backend scaling requires moving those two stores to Redis.

---

## Future Improvements

- Back WS single-use tickets and sliding-window rate limits with Redis for stateless horizontal scaling across N backend replicas.
- Bidirectional Alertmanager silence synchronization & auto-resolve grace timer background worker loop.
- Additional webhook adapters (PagerDuty, Opsgenie, Datadog, Grafana) and OpenTelemetry trace-ID correlation links inside Incident Details.

---

## Documentation Index
- [Production Deployment Guide](docs/deployment-guide.md)
- [Company Demo & PoC Pilot Guide](docs/company-demo-and-pilot-guide.md)
- [Interview & Architecture Preparation Guide](docs/interview-preparation.md)
- [Security & User Management Guide](docs/security-and-user-management.md)
- [Cross-Platform PWA & Web Push Guide](docs/pwa-installation.md)
- [Prometheus & Slack Integrations](docs/integrations.md)
- [Webhook API Reference](docs/webhook-api.md)
- [Deduplication & Correlation Algorithms](docs/dedup-and-correlation.md)
- [WebSocket Real-Time Architecture](docs/websocket-architecture.md)
- [Complete Testing & Performance Report](docs/test-and-performance-report.md)
