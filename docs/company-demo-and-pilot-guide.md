# IntelliTriage Company Demonstration & Pilot Guide

> **Notice:** All users, incidents, services, and alerts created by the demonstration seeder (`python -m app.cli seed-demo`) are **100% synthetic PoC data** generated for walkthroughs and company pilot evaluation.

---

## 1. Booting the Complete Synthetic Demo Environment

### Option A — Docker Compose (Single-Command Local Stack)
```bash
cp .env.example .env
# Optional: generate VAPID keys for live Web Push testing and append to .env
cd backend && uv run python -m app.cli generate-vapid && cd ..
docker compose -f infra/docker-compose.yml up -d --build
```
The backend container entrypoint ([backend/docker-entrypoint.sh](../../backend/docker-entrypoint.sh)) automatically:
1. Runs `alembic upgrade head`.
2. Runs `python -m app.cli seed-demo` (`RUN_DEMO_SEED=true` in `infra/docker-compose.yml`).
3. Starts Nginx at `http://localhost` (plus FastAPI `:8000`, Postgres bound to `127.0.0.1:5432`, Prometheus `:9090`, and Alertmanager `:9093`).

### Option B — Local Python + Vite Dev Workflow
```powershell
docker compose -f infra/docker-compose.yml up -d postgres prometheus alertmanager
cd backend
.venv\Scripts\alembic.exe upgrade head
.venv\Scripts\python.exe -m app.cli seed-demo
.venv\Scripts\uvicorn.exe app.main:app --port 8000
```
In a second terminal:
```powershell
cd frontend
npm run dev
```
Open `http://localhost:5173`.

---

## 2. Synthetic Demo User Accounts & RBAC Roles

| Email | Role | Password (Local Demo Default) | Allowed Capabilities in Demo |
| --- | --- | --- | --- |
| `admin@intellitriage.local` | `admin` | From `BOOTSTRAP_ADMIN_PASSWORD` in `.env` (`ChangeMe123!Strong`) | Full platform access: user/team provisioning, API keys, Slack config, silences, correlation rules, triage, audit logs |
| `sre.demo@intellitriage.local` | `responder` | `DemoSre123!Strong` *(seeded only by `seed-demo`)* | Triage incidents (Acknowledge, Investigate, Resolve, add notes), run Alert Simulator, create silences & rules, manage own Web Push preferences; blocked from Admin user/API-key/audit mutations (`403`) |
| `viewer.demo@intellitriage.local` | `viewer` | `DemoViewer123!Strong` *(seeded only by `seed-demo`)* | Read-only dashboards, incidents, analytics, service health, alerts; UI hides provisioning/triage controls and backend enforces `403` on writes |

*Never run `seed-demo` in production (`RUN_DEMO_SEED=false` in `infra/docker-compose.prod.yml`). `seed_demo_data` explicitly refuses to execute outside `development`, `local`, or `test` environments.*

### Optional Secondary Tenant Escalation Dataset (`--multi-tenant`)

When evaluating multi-tenant isolation, team rosters, and timed escalation workflows locally, append `--multi-tenant`:

```powershell
cd backend
.\.venv\Scripts\python.exe -m app.cli seed-demo --multi-tenant
```

This idempotently adds a second isolated demo organization (`acme-fintech-demo` — **Acme FinTech Demo**) without touching or overwriting existing records:
- **Demo Users:** `admin.acme@demo.intellitriage.invalid` (`org_admin`) and `oncall.acme@demo.intellitriage.invalid` (`engineer`), created with fresh random strong per-creation passwords (no static insecure defaults).
- **On-Call Team & Policy:** `finops-oncall` team + 2-step **Acme FinOps 2-Step Escalation** policy (Step 1 immediate to `finops-oncall`, Step 2 `+15m` escalation to `admin.acme`).
- **Services & Escalation Incident:** `ledger-api` (bound to `finops-oncall` and the escalation policy) -> `settlement-db` dependency, plus an active `P1` incident at `escalation_step = 1` with `next_escalation_at` scheduled so the Escalation Status panel on **Incident Details** can be inspected immediately.

---

## 3. Seeded Synthetic Incidents & Dependency Topology

`python -m app.cli seed-demo` idempotently seeds **7 services**, **5 dependency edges** (`api-gateway -> checkout-api -> payment-gateway / postgres-primary`, `payments-worker -> redis-queue`, `intellitriage-api -> postgres-primary`), and **4 incidents**:

1. **#1001 (`P1`, `investigating`) — Checkout 5xx Spike & PostgreSQL Connection Saturation:**
   - Groups 3 firing alerts across dependent services (`PostgresConnectionSaturation` × 6 repeats, `Checkout5xxErrorSpike` × 12 repeats, `CheckoutLatencyP99High` × 5 repeats) with an SRE investigation note and dependency-saturation RCA hypothesis.
2. **#1002 (`P1`, `triggered`) — Payment Gateway Upstream Timeout Outage:**
   - Unacknowledged critical incident ready for live triage and Slack/Push demonstration.
3. **#1003 (`P2`, `acknowledged`) — Payments Worker Settlement Queue Backlog:**
   - High-severity worker lag incident assigned to on-call demo responder.
4. **#1004 (`P3`, `resolved`) — Redis Session & Job Cache Eviction Burst:**
   - Resolved incident demonstrating MTTR/MTTA metrics and alert noise reduction analytics.

---

## 4. 10-Minute Live Demonstration Workflow

1. **Executive Overview (`admin@intellitriage.local` -> `/dashboard`):**
   - Point out top KPIs: **Total Alerts**, **Unique Alerts**, **Duplicate Alerts**, **Alert Noise Reduction %**, **Open / Critical Incidents**, service health tiles (`checkout-api`, `postgres-primary`, `payment-gateway`), severity distribution, and real-time activity feed.
2. **Real-Time Multi-Device Sync (Desktop Chrome/Edge + Android Chrome / 2nd Browser Window):**
   - Open IntelliTriage as standalone installed PWA on Desktop AND a second window (or Android phone via `adb reverse` / HTTPS).
   - Verify green **WS Live** status pill in top bar on both screens.
3. **Alert Simulator Deduplication & Correlation (`/simulator`):**
   - Generate or paste an ingestion API key (or create one in **API Integrations**).
   - Run **Duplicate Alerts (10×)** -> show `10` webhook alerts collapsed into **1 unique alert** (`occurrence_count = 10`), preserving all `AlertEvent` audit records.
   - Run **Payment Service Outage** or **100 Alerts Stress Test** -> observe **both open browser/PWA windows update live counters and incident lists automatically without manual reload**.
4. **Incident Triage, Escalation Status & Root-Cause Analysis (`/incidents` -> Click Incident #1002 / #1001):**
   - Inspect the **Escalation Status** panel (`escalation_step`, `next_escalation_at`, bound escalation policy name, and dispatched notifications) along with **Root-Cause Hypotheses**.
   - Click **Acknowledge** -> confirm `Escalation Status` changes immediately to **Acknowledged (stopped)** and clears `next_escalation_at`, then move to **Investigate**, add an engineering investigation note, and inspect **Related Correlated Alerts**.
   - Switch to the second device/window to verify the status & timeline synced immediately.
   - Click **Resolve** cleanly.
4B. **Service Ownership, Teams & Escalation Policies (`/services`):**
   - Show **Registered Services** linked to owner teams and escalation policies, expand **On-Call Teams** to view/manage team rosters (`lead` / `member`), inspect or link **Service Dependencies**, and inspect or create ordered steps under **Escalation Policies**.
5. **Prometheus Alertmanager & Slack Integration (`/integrations`):**
   - Show Prometheus Connection Status (`connected`), payload mapping table, and run **Send Live Test Alert** to hit `/api/v1/alerts/webhook`.
   - Under **Slack**, run **Send Simulated Block Kit Alert** (works even without live Slack credentials) displaying incident ID, severity badge, affected services, alert count, and deep link.
6. **PWA Offline Safety & RBAC Security Audit (`/settings`, `/users`, offline DevTools toggle):**
   - Show **Push Notification Preferences** (`P1`/`P2` severity threshold + `notify_on_resolved`).
   - Toggle browser offline mode: confirm the explicit **Offline Mode** warning banner appears, strict `NetworkOnly` `/api/*` policy prevents serving or caching stale/private API payloads (direct navigation falls back to `/offline.html`), and triage mutation buttons disable safely instead of pretending to process live writes offline.
   - Sign in as `viewer.demo@intellitriage.local` (`viewer`) to prove admin/triage actions are blocked (`403` enforced server-side).

---

## 5. Company Integration Guide (Connecting Real Prometheus / Slack)

1. **Provision Scoped Alertmanager Key:** Admin creates an API key (`ingest:alerts` scope) in **Integrations -> Webhook API Keys** with HMAC signing enabled.
2. **Configure Alertmanager Receiver ([infra/alertmanager/alertmanager.yml](../../infra/alertmanager/alertmanager.yml)):**
   ```yaml
   receivers:
     - name: "intellitriage-webhook"
       webhook_configs:
         - url: "https://triage.yourcompany.com/api/v1/alerts/webhook"
           send_resolved: true
           http_config:
             authorization:
               type: Bearer
               credentials_file: /etc/alertmanager/secrets/intellitriage_api_key
   ```
3. **Standardize Prometheus Labels:** Ensure alert rules emit `service` (matching slugs registered in **Services**), `env`, `cluster`, and `severity` (`critical` / `high` / `warning` / `info`) so correlation rules and dependency graph hypotheses classify blasts accurately. Ephemeral labels (`prometheus_replica`, `replica`, `receive`) are stripped automatically (`DEDUP_IGNORED_LABELS`).
4. **Enable Slack Notifications:** Paste an organization Incoming Webhook URL (`https://hooks.slack.com/services/...`) into **API Integrations -> Slack** (encrypted at rest via Fernet `ENCRYPTION_KEY`) and choose `#incidents` + minimum severity (`P2`).
5. **CLI Burst Verification:** Run [infra/scripts/simulate_alertmanager_burst.py](../../infra/scripts/simulate_alertmanager_burst.py):
   ```bash
   python infra/scripts/simulate_alertmanager_burst.py \
     --url https://triage.yourcompany.com/api/v1/alerts/webhook \
     --api-key <KEY> --burst 20
   ```

---

## 6. Proof-of-Concept (PoC) 2-Week Pilot Rollout Plan

1. **Week 1 — Shadow Ingestion (`P4`/`P3` Non-Critical Clone Route):**
   - Deploy `infra/docker-compose.yml` + `infra/docker-compose.prod.yml` on an isolated internal VM with private Postgres and HTTPS.
   - Configure Alertmanager `continue: true` route to mirror alerts into IntelliTriage alongside existing paging tools (zero disruption to active on-call workflows).
   - Register your top 10–15 critical services and `hard`/`soft` dependencies in IntelliTriage.
2. **Week 2 — Noise Reduction Tuning & Responder Onboarding:**
   - Review **Analytics -> Noise Reduction Ratio** and **Top Noisy Alerts**; add custom `CorrelationRule` entries for noisy clusters/labels and verify zero false incident merges.
   - Provision pilot engineers (`responder` role) and leadership observers (`viewer` role); verify VAPID Web Push delivery on Desktop Chrome/Edge and Android Chrome.
   - Evaluate pilot exit criteria: noise reduction >= 60%, incident grouping accuracy on multi-symptom outages, P1 delivery latency < 5s, verified backup restore drill.


---

## 7. Complete 13-Step End-to-End Verification Script Sequence

For automated or scripted live demonstrations against real PostgreSQL, follow this 13-step progression (verified end-to-end against `postgres:16-alpine`):

1. **Authenticate as Administrator:** Sign in as `admin@intellitriage.local` (`POST /api/v1/auth/login`) and verify viewer RBAC blocks triage mutations (`403`).
2. **Open Operational Dashboard:** Fetch initial KPIs (`GET /api/v1/analytics/summary`) and verify `open_incidents = 0` before injecting traffic.
3. **Generate a Test Alert:** Submit `PostgresPoolExhausted` (`critical`, `service=postgres-primary`, `env=production`) to `POST /api/v1/alerts/webhook` -> creates 1 `P1` incident (`201`).
4. **Generate Duplicate Alerts:** Submit 10 identical firings alternating `prometheus_replica="prom-0"` and `"prom-1"`.
5. **Verify Deduplication:** Confirm zero new incidents created and active alert `occurrence_count = 11`.
6. **Generate Related Dependent Alert:** Submit `CheckoutHttp5xxSpike` (`warning`, `service=checkout-api`, `env=production`, `cluster=us-east-1`).
7. **Verify Correlation vs. Unrelated Isolation:** Confirm `checkout-api` attaches to the `postgres-primary` incident via dependency edge (`attached_alerts = 1`), while an unrelated `payments-worker` alert (`env=staging`, `cluster=eu-west-1`) creates a separate incident.
8. **Inspect Severity & Root-Cause Hypotheses:** Fetch `GET /api/v1/incidents/{id}` -> confirm `P1` severity and `Cascading Dependency Impact (checkout-api<->postgres-primary)` RCA hypothesis.
9. **Acknowledge & Resolve Incident:** Transition status `triggered -> acknowledged -> resolved` via triage endpoints (`200`).
10. **Verify Live WebSocket Updates & Reconnect:** Observe real-time PostgreSQL `LISTEN/NOTIFY` events (`incident.created`, `incident.acknowledged`), close socket, reconnect with a fresh ticket, and observe `incident.resolved`.
11. **Run Simulator Burst:** Exercise `POST /api/v1/webhooks/simulate` (`repeat_count=3`) -> `received=3`, `deduplicated_alerts=2`.
12. **Inspect Integration Settings & Safe Slack Simulation:** Call `GET /api/v1/integrations/status` and `POST /api/v1/integrations/slack/simulate` to inspect Block Kit output without external delivery side effects.
13. **Verify PWA & Push Notification Settings:** Confirm `GET /api/v1/push/vapid-public-key`, SSRF rejection of private push URLs (`422`), and Push subscription `POST` / `PATCH` / `DELETE` preferences.
