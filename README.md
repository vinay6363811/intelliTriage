# IntelliTriage — Alert Deduplication, Incident Correlation & Triage Platform

IntelliTriage is a full-stack DevOps incident engineering platform built for Prometheus alert ingestion, real-time noise reduction, root-cause incident correlation, Slack/Web Push notifications, and cross-platform PC & Android Progressive Web App (PWA) response.

> **Status & Scope Notice:** IntelliTriage is an original, pilot-ready engineering platform validated across unit tests, API integration tests, Workbox PWA builds, and headless Google Chrome checks. Live Docker Compose / PostgreSQL 16 execution, desktop Microsoft Edge CDP, physical Android hardware, and external Slack/FCM endpoints require a live host stack and are documented honestly under **Testing Results** and **Known Limitations**.

---

## Key Capabilities
- **Unified Webhook Ingestion (`POST /api/v1/alerts/webhook`, `POST /api/v1/webhooks/prometheus/{org_slug}`):** Normalizes Prometheus Alertmanager v4 and generic JSON alerts with scoped Bearer API keys, optional HMAC-SHA256 replay checks, CIDR filtering, sliding-window rate limits, active Silence Rule evaluation, and `Idempotency-Key` SHA-256 retry safety.
- **Zero-Race Alert Deduplication:** Canonical SHA-256 label fingerprinting (`DEDUP_IGNORED_LABELS` strips noisy replica labels), PostgreSQL `pg_advisory_xact_lock`, and partial unique active-alert indexing (`uq_alerts_active_dedup_key`) collapse repeat alert storms in place while appending every webhook hit to `alert_events`.
- **Multi-Signal Incident Correlation & Consolidated Analytics:** Groups related alerts using priority-ordered `CorrelationRule` label matchers, cluster/service affinity, infrastructure host matching, registered `ServiceDependency` edges, and sliding time windows—and serves tenant-scoped KPIs, recurring issues, severity trends, and rule-based RCA insights via `GET /api/v1/analytics/summary` in `<= 10` SQL queries (`O(1)` statements, zero N+1 loops).
- **Services, On-Call Rosters & Timed Escalations:** Manage services (`owner_team_id`, `escalation_policy_id`), directional dependencies, on-call team rosters (`lead` / `member`), and ordered multi-step escalation policies (`team` / `user` / `all_responders` with minute delays) driven by PostgreSQL `ix_incidents_escalation_due` and `BackgroundSupervisor`.
- **Real-Time Multi-Worker Sync (`REDIS_URL` + `LISTEN/NOTIFY`):** Exchanges JWTs for single-use tenant-scoped WebSocket tickets (`POST /api/v1/auth/ws-ticket`), fans out post-commit deltas over PostgreSQL `LISTEN/NOTIFY`, shares WS tickets (atomic `SET EX` / Lua `GET`+`DEL`), atomic Lua sliding-window rate limits, and cross-worker `disconnect_user` Pub/Sub revocations via Redis 7 (failing closed on Redis outages while preserving `UVICORN_WORKERS=1` local mode).
- **Cross-Platform PWA & Notifications:** React 19 + Workbox (`src/sw.ts`) supports Desktop Chrome/Edge and Android installation, explicit online/offline status indicators, safe static precaching (`NetworkOnly` for all `/api/*` routes so tokens/incidents are never cached offline), `/offline.html` fallback, automatic app-update prompts, VAPID Web Push with severity preferences, transactional SMTP/dev-preview onboarding emails, and deduplicated Slack Block Kit webhooks.
- **Multi-Tenant Organizations & Enterprise RBAC:** Self-service company registration & email verification, rotating `HttpOnly` refresh cookies with reuse detection, single-use organization invitations, org-scoped `TenantContext`, 3-tier RBAC (`org_admin`, `engineer`, `viewer`), trusted-proxy IP parsing, ReDoS regex validation, secret-scrubbed 422/500 responses, and security audit logging.
- **Customer Complaint / Public Review Module Status:** **Not implemented (intentionally out of scope).** IntelliTriage is focused exclusively on B2B multi-tenant SRE alert ingestion, incident triage, and on-call operations; no public customer complaint intake or company review module exists in this codebase.

---

## Technology Stack & Rationale

| Layer | Technology | Why It Was Chosen |
| --- | --- | --- |
| **Frontend** | React 19, TypeScript, Vite 6, Tailwind CSS v4 | Strong typing across API schemas, responsive dark DevOps console, fast production bundling. |
| **State & Offline PWA** | TanStack Query v5, Zustand, `vite-plugin-pwa` (Workbox InjectManifest) | Keeps JWTs and simulator API keys strictly in memory (Zustand), enforces `NetworkOnly` on `/api/*` so secrets/incidents are never cached offline, handles SW updates & VAPID push notifications. |
- **Backend API & Multi-Worker Coordination** | Python 3.12+, FastAPI, Pydantic v2, Redis 7 (`redis.asyncio`) | Async request/WebSocket handling, strict schema validation, atomic Lua sliding-window rate limits, shared single-use WS tickets & cross-worker Pub/Sub revocation (`UVICORN_WORKERS=1` memory mode also supported). |
| **Database** | PostgreSQL 16, SQLAlchemy 2 (Async), Alembic | JSONB + GIN indexing for arbitrary Prometheus labels, partial unique indexes, `pg_advisory_xact_lock`, `SELECT ... FOR UPDATE SKIP LOCKED`, and `LISTEN/NOTIFY` event fan-out. |
| **Security & Messaging** | `argon2-cffi`, PyJWT, Cryptography (Fernet), `pywebpush`, `httpx` | Modern password hashing, symmetric secret encryption for Slack/HMAC keys, and standards-compliant ECDSA P-256 Web Push. |
| **Packaging & Ops** | Docker Compose, Nginx 1.27, Prometheus, Alertmanager, GitHub Actions CI | Reproducible container topology with internal DB isolation, TLS termination, WS upgrade proxying, and automated CI gates. |

---

## System Architecture

```mermaid
flowchart LR
    Prom["Prometheus + Alertmanager"] -->|"POST /api/v1/alerts/webhook (Bearer Key + HMAC)"| Nginx["Nginx Reverse Proxy (HTTPS / WSS)"]
    Client["Desktop & Android PWA (React + Workbox SW)"] <-->|"HTTPS REST + WSS /api/v1/ws/incidents"| Nginx

    Nginx --> FastAPI["FastAPI Multi-Worker Backend"]
    FastAPI --> Ingest["Adapter, Auth & Idempotency Layer"]
    Ingest --> Engine["Dedup & Dependency Correlation Engine"]
    Engine -->|"pg_advisory_xact_lock + Transactions"| PG["PostgreSQL 16 (Private Network Only)"]
    FastAPI <-->|"WS Tickets, Lua Rate Limit & WS Control"| Redis["Redis 7 (Private Network Only)"]

    PG -->|"Post-Commit NOTIFY + Due Escalations"| Bus["LISTEN/NOTIFY Event Bus & BackgroundSupervisor"]
    Bus --> WS["WebSocketManager Ticket Auth & Broadcast"]
    WS --> Nginx

    FastAPI -->|"BackgroundTasks (New Session)"| Slack["Slack Block Kit Webhooks (Deduplicated)"]
    FastAPI -->|"BackgroundTasks (VAPID ECDSA)"| Push["Web Push Delivery (Desktop & Android)"]
```

---

## Database ER Diagram

```mermaid
erDiagram
    organizations ||--o{ organization_memberships : scopes
    organizations ||--o{ organization_invitations : invites
    organizations ||--o{ services : owns
    organizations ||--o{ escalation_policies : configures
    organizations ||--o{ incidents : isolates

    users ||--o{ organization_memberships : holds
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

Core supporting tables (`28` total domain tables): `company_registrations`, `password_reset_tokens`, `webhook_deliveries` (`idempotency_key` + `payload_sha256`), `integration_configs` (Fernet-encrypted Slack settings), `integration_delivery_logs`, and `foundation_checks`.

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
Open `http://localhost:5173`. Synthetic demo accounts created by `seed-demo` (`admin`, `responder`, `viewer`) — plus the optional `uv run python -m app.cli seed-demo --multi-tenant` secondary-organization escalation dataset — are documented in [docs/company-demo-and-pilot-guide.md](docs/company-demo-and-pilot-guide.md). **Rotate all passwords and secrets before deploying outside localhost.**

---

## API Summary

Interactive Swagger UI is enabled automatically in development/staging at `GET /docs` (disabled in `APP_ENV=production`). Full webhook schemas are documented in [docs/webhook-api.md](docs/webhook-api.md).

| Area | Endpoint(s) | Auth / Role |
| --- | --- | --- |
| **Health & Metrics** | `GET /health/live`, `GET /health/ready`, `POST /health/db-test`, `GET /metrics` | `/live` & `/ready` public; `/db-test` admin; `/metrics` protected in prod |
| **Onboarding, Auth & Invites** | `POST /api/v1/auth/register-company`, `/verify-email`, `/login`, `/refresh`, `/logout`, `/forgot-password`, `/reset-password`, `/ws-ticket`, `/invitations/accept` | Public auth/signup; JWT for sessions |
| **Organizations & Members** | `GET/PATCH /api/v1/organizations/current/profile`, `/settings`, `/members`, `/invitations` | Authenticated org members; writes `org_admin` |
| **Alert Ingestion & Explorer** | `POST /api/v1/alerts/webhook` *(+ `/webhooks/prometheus/{org_slug}`)*, `GET /api/v1/alerts`, `GET /alerts/{id}/events` | Scoped `ApiKey` (+ optional HMAC) for webhook; JWT for reads |
| **Incidents & Triage** | `GET /api/v1/incidents`, `/{id}`, `POST /acknowledge`, `/investigate`, `/resolve`, `/reopen`, `/comments`, `/assign`, `/split`, `/merge` | `viewer` read; `org_admin` / `engineer` write |
| **Services, Teams & Escalations** | `/api/v1/services` *(CRUD + `/dependencies`)*, `/api/v1/teams` *(CRUD + `/{id}/members`)*, `/api/v1/escalation-policies` *(CRUD)*, `/api/v1/correlation-rules`, `/api/v1/silences` | `viewer` read; `org_admin` catalog/policies/teams; `engineer` rules/silences |
| **Simulator & Integrations** | `GET /api/v1/integrations/status`, `/integrations/prometheus/*`, `PUT /slack`, `POST /slack/test`, `POST /webhooks/simulate` | `org_admin` / `engineer` (credentials `org_admin`) |
| **PWA Web Push** | `GET /api/v1/push/vapid-public-key`, `POST/PATCH/DELETE /api/v1/push/subscriptions`, `POST /test`, `GET /deliveries` | Authenticated user (strict per-user & org ownership) |
| **Analytics, Audit & Legacy Admin** | `GET /api/v1/analytics/summary`, `GET /api/v1/audit-logs`, `/api/v1/users` *(legacy)*, `/api/v1/api-keys` *(legacy)* | `org_admin` for legacy admin/audit logs |
| **Real-Time Stream** | `WS / WSS /api/v1/ws/incidents?ticket=...` | Single-use short-lived org-scoped WS ticket |

---

## Documentation Index

- [Architecture & Database Schema Overview](docs/architecture-and-schema.md) — End-to-end component topology, PostgreSQL 16 schema tables (`28` domain tables), migrations `0001`–`0011`, and API endpoints.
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

See complete tables, live PostgreSQL/Redis timings, CI pipeline details, and reproduction commands in [docs/test-and-performance-report.md](docs/test-and-performance-report.md).

- **Backend (`ruff` + `mypy` + `pytest`):** `ruff check app tests` (`All checks passed!`) & `mypy app` (`75` source files, `0` issues); **155 backend tests** (`127` unit/API/security tests + `26` live PostgreSQL 16 integration tests via `pytest -m postgres` + `2` live Redis 7 multi-worker integration tests via `pytest -m redis`). Alembic `upgrade` / reversible `downgrade` / `upgrade` verified through `0011_phase_j_escalations`.
- **Frontend (`tsc` + `vitest` + `vite build`):** `tsc -b --noEmit` exits `0`, **60 Vitest tests across 20 files pass**, `vite build` compiles `dist/sw.js` (`10` precached entries) with `0` secret strings leaked into `dist/assets/*.js` or `dist/sw.js`.
- **CI Workflow (`.github/workflows/ci.yml`):** Configured with `postgres:16-alpine` and `redis:7-alpine` service containers running live `alembic upgrade head`, `downgrade base`, re-`upgrade head`, `ruff`, `mypy`, full `pytest -v`, frontend `typecheck`/`vitest`/`vite build`/secret scan, and `docker compose` validation (local YAML syntax parsed cleanly; remote GitHub runner execution awaits repository push).
- **Docker, Nginx & DB Recovery:** `docker compose` dev and prod override configs validate cleanly (`exit 0`); non-root `infra-backend:latest` (`uid=999 appuser`) and non-root `infra-frontend:latest` (`uid=101 nginx`, `:8080`) production images build cleanly with zero embedded secrets; `nginx -t` validates both `nginx.conf` and `nginx.prod.conf`; live `pg_dump` (`backups/intellitriage_phase_k_20261211.dump`), `pg_restore --list`, and isolated `intellitriage_restore_test` restoration (`29` tables, `0011_phase_j_escalations`) verified cleanly alongside `init_db_roles.sql`.
- **Live E2E & Controlled Benchmarks:** Earlier Phase 10 E2E benchmarks measured `106.82 ms` Postgres `NOTIFY`->WebSocket latency and `72.3 alerts/sec` on a 100-alert batch; consolidated `GET /api/v1/analytics/summary` executes inside a bounded `<= 10`-statement O(1) SQL budget on PostgreSQL 16.

---

## Known Limitations

1. **External Integrations & Mobile Device Hardware:** Real Slack (`hooks.slack.com`), SMTP transactional email relays, and third-party Web Push relays (`fcm.googleapis.com`, etc.) were not invoked against external company credentials or physical Android hardware (`adb` device absent); they are verified via built-in simulation, SSRF boundary tests, and headless Chrome (`chrome.exe`) DevTools emulation (`Pixel 8` `390x844` + `1440x900`).
2. **Headless Edge Sandbox Timeout:** Desktop Chrome CDP installation/offline checks executed cleanly, whereas `msedge.exe` headless CDP timed out inside the Windows sandbox; Microsoft Edge install UX relies on Chromium shared manifest/SW compatibility until tested interactively outside the sandbox.
3. **Host TLS Certificates Required for Prod Compose:** Production Compose (`infra/docker-compose.prod.yml`) requires operator-provided TLS certificates in `infra/nginx/certs/` and explicit `CORS_ORIGINS`/`ALLOWED_HOSTS` configuration matching the production domain. When running without Redis, keep `UVICORN_WORKERS=1`.
4. **Remote GitHub Actions Runner:** `.github/workflows/ci.yml` syntax and underlying PostgreSQL/Redis/frontend steps were verified locally; remote GitHub Actions cloud execution occurs once pushed to GitHub.

---

## Future Improvements

- Wrap Capacitor native Android packaging (proposal in [docs/android-capacitor-proposal.md](docs/android-capacitor-proposal.md)) if Play Store / APNS distribution is later required.
- Bidirectional Alertmanager silence synchronization and additional webhook adapters (PagerDuty, Opsgenie, Datadog, Grafana) plus OpenTelemetry trace-ID correlation links inside Incident Details.
