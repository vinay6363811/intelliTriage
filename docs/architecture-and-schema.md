# IntelliTriage Complete Architecture, Database Schema & API Overview

This document provides the end-to-end technical architecture, PostgreSQL 16 schema overview across all 22 domain tables, Alembic migration history, and complete FastAPI endpoint inventory.

---

## 1. System Architecture

```mermaid
flowchart LR
    Prom["Prometheus + Alertmanager v4 / Custom JSON"] -->|"HTTPS POST /api/v1/alerts/webhook\nBearer API Key + Optional HMAC-SHA256"| Nginx["Nginx Reverse Proxy\n(TLS, HSTS, CSP, /metrics -> 403)"]
    Nginx --> FastAPI["FastAPI Backend (Python 3.12+)\nTrustedHost + RateLimit + Ingestion"]
    FastAPI -->|"Async SQLAlchemy + asyncpg\npg_advisory_xact_lock + Partial Unique Index"| PG["PostgreSQL 16\n(22 Tables + LISTEN/NOTIFY)"]
    PG -->|"NOTIFY intellitriage_events"| FastAPI
    FastAPI -->|"Authenticated WSS\n/api/v1/ws/incidents?ticket=..."| Browser["PC / Android Chrome PWA\nReact 19 + Zustand + TanStack Query"]
    FastAPI -->|"SSRF-Checked Block Kit"| Slack["Slack Incoming Webhook / Simulator"]
    FastAPI -->|"ECDSA P-256 VAPID pywebpush"| Push["Browser Push Services"]
```

### Key Architectural Layers
- **Reverse Proxy (`infra/nginx/nginx.prod.conf`):** Terminates TLS 1.2/1.3, enforces `HTTP/2`, sets HSTS/CSP/`X-Frame-Options: DENY` headers, disables cache on `/sw.js`, blocks external `/metrics` (`403`), and proxies WebSocket upgrades to FastAPI.
- **API & Triage Engine (`backend/app`):** Async FastAPI server (`app.main`) executing input normalization (`alert_adapters.py`), silence matching (`silence_service.py`), SHA-256 deduplication (`deduplication_service.py`), rule/dependency/infra correlation (`correlation_service.py`), heuristic root-cause scoring (`root_cause.py`), and transactional persistence (`ingestion_service.py`).
- **Real-Time Event Bus (`backend/app/core/event_bus.py`):** Emits PostgreSQL `NOTIFY` payloads after transaction commit so every connected browser and mobile PWA session synchronizes automatically via `/api/v1/ws/incidents`.
- **Frontend PWA (`frontend/src`):** React 19 + TypeScript + Vite SPA paired with a Workbox `InjectManifest` service worker (`src/sw.ts`) using `NetworkOnly` for `/api/*` and `/offline.html` for disconnected navigation.

---

## 2. PostgreSQL 16 Database Schema Overview

Schema changes are managed strictly by Alembic in [`backend/alembic/versions`](../backend/alembic/versions):
- `0001_initial_schema.py` — Core identity, services, alerts, incidents, notifications, and system tables.
- `0002_webhook_deliveries.py` — `webhook_deliveries` idempotency store and delivery digests.
- `0003_correlation_and_dependencies.py` — `service_dependencies` edges, `silence_rules`, and correlation metadata.
- `0004_integrations_and_slack.py` — `integration_configs` encrypted secret storage & Slack delivery columns.
- `0005_push_preferences.py` — Per-device push severity thresholds (`min_severity`, `notify_on_resolved`).

### Complete Table Inventory (22 Domain Tables + `alembic_version`)

| Domain | Tables | Key Constraints & Design Role |
| --- | --- | --- |
| **Users & Auth** | `users`, `refresh_tokens`, `teams`, `team_members` | Argon2id password hashes, `role` (`admin` / `responder` / `viewer`), rotating SHA-256 refresh token family reuse tracking, SRE team memberships. |
| **Services & Escalation** | `services`, `service_dependencies`, `escalation_policies`, `escalation_steps` | Service catalog (`slug`, `default_severity`), directional upstream/downstream dependency edges (`hard`/`soft`) used for cascading correlation & RCA, escalation targets. |
| **Alerts & Ingestion** | `alerts`, `alert_events`, `silence_rules`, `webhook_deliveries` | Partial unique index `uq_alerts_active_dedup_key` ensures at most one active `firing` row per `dedup_key` while preserving historical `alert_events`; `silence_rules` suppress noisy matches; `webhook_deliveries` enforces `Idempotency-Key` SHA-256 replay protection. |
| **Incidents & Correlation** | `incidents`, `incident_alerts`, `incident_timeline`, `correlation_rules` | Sequences (`incident_number`), `P1`–`P4` severity & priority score, many-to-one `incident_alerts` links with `correlation_reason` / `correlation_score`, timeline comments/transitions, custom label rules. |
| **Notifications & Audit** | `api_keys`, `push_subscriptions`, `notification_logs`, `integration_configs`, `audit_logs` | Scoped Bearer webhook keys (`ingest:alerts`, `metrics:read`) + encrypted HMAC secrets, VAPID Web Push endpoints, notification dedup tags (`notification_logs`), encrypted Slack webhook config, immutable `audit_logs`. |
| **System Health** | `foundation_checks` | Real PostgreSQL write/read diagnostic probe rows exercised by `POST /health/db-test`. |

### Least-Privilege Database Role Separation

Production initialization ([`backend/scripts/init_db_roles.sql`](../backend/scripts/init_db_roles.sql)) separates schema owners from runtime execution:
- `intellitriage_migrator` — Schema migrations (`alembic upgrade head`).
- `intellitriage_app` — DML-only (`SELECT`, `INSERT`, `UPDATE`, `DELETE`) on runtime tables; DDL statements (`CREATE TABLE`, `DROP`) are denied by PostgreSQL.

---

## 3. API Endpoint Inventory

All API endpoints are mounted under `/api/v1` (except root probes `/health/live`, `/health/ready`, `/health/db-test`, `/metrics`).

| Group | Endpoints |
| --- | --- |
| **Health & Telemetry** | `GET /health/live`, `GET /health/ready`, `POST /health/db-test` (`admin`), `GET /metrics` (guarded in prod via `metrics:read` API key / CIDR) |
| **Authentication & Tickets** | `POST /api/v1/auth/login`, `POST /api/v1/auth/refresh`, `POST /api/v1/auth/logout`, `POST /api/v1/auth/change-password`, `GET /api/v1/auth/me`, `POST /api/v1/auth/ws-ticket` |
| **Webhook Ingestion & Alerts** | `POST /api/v1/alerts/webhook`, `POST /api/v1/webhooks/prometheus`, `POST /api/v1/webhooks/simulate`, `GET /api/v1/alerts`, `GET /api/v1/alerts/{alert_id}`, `GET /api/v1/alerts/{alert_id}/events` |
| **Incidents & Triage** | `GET /api/v1/incidents`, `GET /api/v1/incidents/{incident_id}`, `POST /api/v1/incidents/{incident_id}/acknowledge`, `POST /api/v1/incidents/{incident_id}/investigate`, `POST /api/v1/incidents/{incident_id}/resolve`, `POST /api/v1/incidents/{incident_id}/reopen`, `POST /api/v1/incidents/{incident_id}/assign`, `POST /api/v1/incidents/{incident_id}/comments`, `POST /api/v1/incidents/{incident_id}/merge`, `POST /api/v1/incidents/{incident_id}/split`, `GET /api/v1/incidents/{incident_id}/timeline` |
| **Catalog, Rules & Silences** | `GET/POST /api/v1/services`, `GET/POST /api/v1/services/dependencies`, `GET/POST /api/v1/teams`, `GET/POST/PATCH/DELETE /api/v1/rules`, `POST /api/v1/rules/dry-run`, `GET/POST/DELETE /api/v1/silences` |
| **Analytics & Admin** | `GET /api/v1/analytics/summary`, `GET /api/v1/audit-logs`, `GET/POST/PATCH /api/v1/users`, `GET/POST/DELETE /api/v1/api-keys` |
| **Integrations & Web Push** | `GET /api/v1/integrations/status`, `PUT/DELETE /api/v1/integrations/slack`, `GET /api/v1/integrations/slack/deliveries`, `POST /api/v1/integrations/slack/test`, `POST /api/v1/integrations/slack/simulate`, `GET /api/v1/push/vapid-public-key`, `GET/POST/PATCH/DELETE /api/v1/push/subscriptions`, `POST /api/v1/push/test` |
| **WebSocket Real-Time Stream** | `WS /api/v1/ws/incidents?ticket=...` |
