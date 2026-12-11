# IntelliTriage Complete Architecture, Database Schema & API Overview

This document provides the end-to-end technical architecture, PostgreSQL 16 schema overview across all 28 domain tables, Alembic migration history (`0001`–`0011`), and complete FastAPI endpoint inventory.

---

## 1. System Architecture

```mermaid
flowchart LR
    Prom["Prometheus + Alertmanager v4 / Custom JSON"] -->|"HTTPS POST /api/v1/alerts/webhook\nBearer API Key + Optional HMAC-SHA256"| Nginx["Nginx Reverse Proxy\n(TLS, HSTS, CSP, /metrics -> 403)"]
    Nginx --> FastAPI["FastAPI Backend (Multi-Worker Uvicorn)\nTrustedHost + RateLimit + Ingestion"]
    FastAPI -->|"Async SQLAlchemy + asyncpg\npg_advisory_xact_lock + Partial Unique Index"| PG["PostgreSQL 16\n(28 Tables + LISTEN/NOTIFY)"]
    FastAPI <-->|"Shared WS Tickets, Lua Rate Limit\n& Cross-Worker WS Control"| Redis["Redis 7 (Internal Network Only)\nnoeviction + AOF"]
    PG -->|"NOTIFY intellitriage_events"| FastAPI
    FastAPI -->|"Authenticated WSS\n/api/v1/ws/incidents?ticket=..."| Browser["PC / Android Chrome PWA\nReact 19 + Zustand + TanStack Query"]
    FastAPI -->|"SSRF-Checked Block Kit"| Slack["Slack Incoming Webhook / Simulator"]
    FastAPI -->|"ECDSA P-256 VAPID pywebpush"| Push["Browser Push Services"]
```

### Key Architectural Layers
- **Reverse Proxy (`infra/nginx/nginx.prod.conf`):** Terminates TLS 1.2/1.3, enforces `HTTP/2`, sets HSTS/CSP/`X-Frame-Options: DENY` headers, disables cache on `/sw.js`, blocks external `/metrics` (`403`), and proxies WebSocket upgrades and REST traffic to multi-worker FastAPI and non-root frontend Nginx (`:8080`).
- **API & Triage Engine (`backend/app`):** Async FastAPI server (`app.main`) executing input normalization (`alert_adapters.py`), silence matching (`silence_service.py`), SHA-256 deduplication (`deduplication_service.py`), rule/dependency/infra correlation (`correlation_service.py`), heuristic root-cause scoring (`incident_service.py` -> `build_root_cause_hypotheses`), timed escalation policy dispatch (`escalation_service.py` driven by `workers/supervisor.py`), consolidated analytics (`analytics_service.py` + `phase_g_analytics_service.py`), and transactional persistence (`ingestion_service.py`).
- **Redis Multi-Worker Coordination (`backend/app/core/redis_client.py`):** When `REDIS_URL` is configured, shares atomic sliding-window rate limits (`rate_limit.py` Lua script), single-use WebSocket handshake tickets (`ws_manager.py` `SET EX` + atomic Lua `GET`+`DEL`), and cross-worker `disconnect_user` Pub/Sub revocations (`{prefix}:ws_control`). Fails closed (`HTTP 503` / `WS 1008`) on Redis outages instead of falling back to unsafe per-worker RAM, while preserving `UVICORN_WORKERS=1` single-worker memory mode when `REDIS_URL` is unset.
- **Real-Time Event Bus (`backend/app/core/event_bus.py`):** Emits PostgreSQL `NOTIFY` payloads after transaction commit so every Uvicorn worker receives domain events and synchronizes connected browser and mobile PWA sessions automatically via tenant-scoped `/api/v1/ws/incidents`.
- **Frontend PWA (`frontend/src`):** React 19 + TypeScript + Vite SPA paired with a Workbox `InjectManifest` service worker (`src/sw.ts`) using `NetworkOnly` for `/api/*` and `/offline.html` for disconnected navigation.

---

## 2. PostgreSQL 16 Database Schema Overview

Schema changes are managed strictly by Alembic in [`backend/alembic/versions`](../backend/alembic/versions):
- `0001_initial_schema.py` — Core identity, services, alerts, incidents, notifications, and system tables.
- `0002_webhook_deliveries.py` — `webhook_deliveries` idempotency store and delivery digests.
- `0003_correlation_and_dependencies.py` — `service_dependencies` edges, `silence_rules`, and correlation metadata.
- `0004_integrations_and_slack.py` — `integration_configs` encrypted secret storage & Slack delivery columns.
- `0005_push_preferences.py` — Per-device push severity thresholds (`min_severity`, `notify_on_resolved`).
- `0006_multi_tenancy.py` — `organizations` & `organization_memberships`, tenant `organization_id` columns, and org-scoped composite constraints.
- `0007_company_onboarding.py` — `company_registrations` & `password_reset_tokens` for self-service company signup and email verification.
- `0008_team_invitations.py` — `organization_invitations` expiring single-use invite token workflow.
- `0009_integration_portal.py` — Organization-scoped Prometheus Alertmanager integration metadata and key rotation support.
- `0010_phase_f_ingestion_telemetry.py` — `integration_delivery_logs` persisted ingestion status, rejection counts, and audit timestamps.
- `0011_phase_j_escalations.py` — `uq_escalation_steps_policy_order`, step timing validation constraint, and `ix_incidents_escalation_due` partial index for due escalation scans.

### Complete Table Inventory (28 Domain Tables + `alembic_version`)

| Domain | Tables | Key Constraints & Design Role |
| --- | --- | --- |
| **Tenancy & Onboarding** | `organizations`, `organization_memberships`, `organization_invitations`, `company_registrations`, `password_reset_tokens` | Tenant boundaries (`org_admin`, `engineer`, `viewer`), email verification workflow, single-use expiring team invitations, password reset tokens. |
| **Users & Auth** | `users`, `refresh_tokens`, `teams`, `team_members` | Argon2id password hashes, rotating SHA-256 refresh token family reuse tracking, organization-scoped on-call SRE teams and rosters (`lead` / `member`). |
| **Services & Escalation** | `services`, `service_dependencies`, `escalation_policies`, `escalation_steps` | Service catalog (`slug`, `owner_team_id`, `escalation_policy_id`, `default_severity`), directional upstream/downstream dependency edges (`hard`/`soft`), ordered timed notification steps (`team` / `user` / `all_responders`). |
| **Alerts & Ingestion** | `alerts`, `alert_events`, `silence_rules`, `webhook_deliveries`, `integration_delivery_logs` | Partial unique index `uq_alerts_active_dedup_key` ensures at most one active `firing` row per `(organization_id, dedup_key)` while preserving historical `alert_events`; `silence_rules` suppress noisy matches; `webhook_deliveries` enforces `Idempotency-Key` SHA-256 replay protection. |
| **Incidents & Correlation** | `incidents`, `incident_alerts`, `incident_timeline`, `correlation_rules` | Sequences (`incident_number`), `P1`–`P4` severity & priority score, `escalation_step` & `next_escalation_at` timers (`ix_incidents_escalation_due`), many-to-one `incident_alerts` links, immutable timeline entries (`policy_escalated`, `acknowledged`, etc.). |
| **Notifications & Audit** | `api_keys`, `push_subscriptions`, `notification_logs`, `integration_configs`, `audit_logs` | Scoped Bearer webhook keys (`ingest:alerts`, `metrics:read`) + encrypted HMAC secrets, VAPID Web Push endpoints, deduped Slack/Push/Email dispatch tracking (`notification_logs`), encrypted Slack/Prometheus configs, immutable `audit_logs`. |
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
| **Auth, Signup & Invites** | `POST /api/v1/auth/register-company`, `/verify-email`, `/resend-verification`, `/forgot-password`, `/reset-password`, `/login`, `/refresh`, `/logout`, `/change-password`, `/ws-ticket`, `GET /me`, `/invitations/preview`, `POST /invitations/accept` |
| **Organization & Team Portal** | `GET/PATCH /api/v1/organizations/current/profile`, `/settings`, `POST /onboarding/complete`, `/skip`, `GET/PATCH/DELETE /organizations/current/members/{id}`, `GET/POST/DELETE /organizations/current/invitations` |
| **Webhook Ingestion & Alerts** | `POST /api/v1/alerts/webhook`, `POST /api/v1/webhooks/prometheus`, `POST /api/v1/webhooks/prometheus/{org_slug}`, `POST /api/v1/webhooks/simulate`, `GET /api/v1/alerts`, `GET /api/v1/alerts/{alert_id}`, `GET /api/v1/alerts/{alert_id}/events` |
| **Incidents & Triage** | `GET /api/v1/incidents`, `GET /api/v1/incidents/{incident_id}`, `POST /api/v1/incidents/{incident_id}/acknowledge`, `POST /api/v1/incidents/{incident_id}/investigate`, `POST /api/v1/incidents/{incident_id}/resolve`, `POST /api/v1/incidents/{incident_id}/reopen`, `POST /api/v1/incidents/{incident_id}/assign`, `POST /api/v1/incidents/{incident_id}/comments`, `POST /api/v1/incidents/{incident_id}/merge`, `POST /api/v1/incidents/{incident_id}/split`, `GET /api/v1/incidents/{incident_id}/timeline` |
| **Services, Teams & Escalations** | `GET/POST/PATCH/DELETE /api/v1/services`, `GET/POST/DELETE /api/v1/services/dependencies`, `GET/POST/PATCH/DELETE /api/v1/teams`, `GET/POST/DELETE /api/v1/teams/{team_id}/members`, `GET/POST/PATCH/DELETE /api/v1/escalation-policies` |
| **Rules & Silences** | `GET/POST/PATCH/DELETE /api/v1/correlation-rules` *(+ `/api/v1/rules` legacy aliases)*, `POST /api/v1/correlation-rules/dry-run`, `GET/POST/DELETE /api/v1/silences` |
| **Analytics & Legacy Admin** | `GET /api/v1/analytics/summary`, `GET /api/v1/audit-logs`, `GET/POST/PATCH /api/v1/users` *(legacy compatibility)*, `GET/POST/DELETE /api/v1/api-keys` *(legacy compatibility)* |
| **Integrations & Web Push** | `GET /api/v1/integrations/status`, `GET/PUT /integrations/prometheus`, `POST/PATCH/DELETE /integrations/prometheus/credentials` *(+ `/rotate`, `/test`, `/deliveries`)*, `PUT/DELETE /api/v1/integrations/slack`, `GET /api/v1/integrations/slack/deliveries`, `POST /api/v1/integrations/slack/test`, `POST /api/v1/integrations/slack/simulate`, `GET/POST/PATCH/DELETE /api/v1/push/subscriptions`, `POST /api/v1/push/test`, `GET /api/v1/push/deliveries` |
| **WebSocket Real-Time Stream** | `WS /api/v1/ws/incidents?ticket=...` |

---

## 4. Escalation Lifecycle & Consolidated Analytics

1. **Incident Escalation Policies (`backend/app/services/escalation_service.py`):**
   - When an incident triggers on a service with a bound `escalation_policy_id`, the policy's step 1 is initialized or evaluated immediately (`delay_minutes == 0`) or scheduled on `Incident.next_escalation_at`.
   - The `BackgroundSupervisor` polls due `triggered` incidents using partial index `ix_incidents_escalation_due`, dispatches notifications (`Slack`, `Web Push`, and transactional `Email` where configured) with deterministic dedup tags, records `policy_escalated` timeline events, and advances `escalation_step` / `next_escalation_at`.
   - Acknowledging, investigating, resolving, or suppressing an incident clears `next_escalation_at` cleanly so escalation notifications stop immediately.
2. **Analytics Query Consolidation (`analytics_service.py` & `phase_g_analytics_service.py`):**
   - `GET /api/v1/analytics/summary` computes KPIs, service health, alert trends, resolved trends, recurring issues, severity trends, and rule-based RCA summaries inside a bounded `<= 10` SQL query pass (`O(1)` statements regardless of alert/incident count, with zero N+1 loops and strict `organization_id` predicates).
