# IntelliTriage Production Deployment Guide

This guide describes how to deploy IntelliTriage for a **staging pilot** or **production environment** using Docker Compose or managed cloud services while enforcing network isolation around PostgreSQL, strict TLS/HTTPS for Web Push & PWA installation, and zero secret exposure.

---

## 1. Secure Target Topology

```
                 HTTPS (443) + WSS (/api/v1/ws/incidents)
  Users (Desktop & Android Chrome / Edge PWA)
                          │
                          ▼
            ┌──────────────────────────┐
            │   Reverse Proxy / Edge   │  TLS 1.2/1.3, HSTS, Security Headers
            │  (Nginx / Caddy / Cloud) │  Cache-Control: no-store on /sw.js
            └───────┬──────────┬───────┘
                    │          │
        /api, /health, /ws     │ / (static SPA + PWA)
                    ▼          ▼
         ┌─────────────────┐ ┌──────────────────┐
         │ FastAPI Backend │ │ Frontend Nginx   │
         │ (uvicorn :8000) │ │ (dist/ bundle)   │
         └────────┬────────┘ └──────────────────┘
                  │
       Private Internal Network Only (NEVER public 5432)
                  │
         ┌────────▼────────┐
         │ PostgreSQL 16   │  sslmode=require + least-privilege role
         │ (persistent vol)│  pg_advisory_xact_lock + LISTEN/NOTIFY
         └─────────────────┘
```

### Critical Network Rules
- **Never expose PostgreSQL (`5432`) publicly.** In Docker Compose production ([infra/docker-compose.prod.yml](../../infra/docker-compose.prod.yml)), `postgres` sits strictly on `intellitriage_internal` (`internal: true`) with `ports: !reset []`. In cloud deployments, place RDS / Managed PostgreSQL in a private subnet accessible only from the FastAPI security group/VPC, or over Tailscale/WireGuard.
- Keep `prometheus` (`9090`) and `alertmanager` (`9093`) on internal networks only; do not expose them on public port `80`/`443`.
- Set `PROTECT_METRICS_IN_PRODUCTION=true` (default) so `/metrics` requires a valid JWT user or scoped API key.

---

## 2. Hosting Options, Costs & Operational Limitations

| Deployment Tier | Suggested Stack | Estimated Monthly Cost* | Key Strengths & Limitations |
| --- | --- | --- | --- |
| **Tier 1 — PoC / Single-VM Demo** | 1× Linux VPS (2 vCPU, 4 GB RAM, 40 GB SSD) running `docker-compose.prod.yml` + Let's Encrypt Certbot | **\$12 – \$24 / mo** (Hetzner CPX21 / DigitalOcean / Lightsail) | Full stack (Nginx TLS, React PWA, FastAPI, Postgres 16, Prometheus, Alertmanager) on one node. **Limitation:** Single point of failure until off-box DB backups and managed DB are enabled. |
| **Tier 2 — Managed Free / Low-Cost Trial** | Cloudflare Pages / Netlify (Frontend) + Render/Fly.io (FastAPI) + Neon Free Postgres | **\$0 – \$15 / mo** | Managed TLS out of the box. **Limitation:** Free backends often cold-start/sleep, dropping idle WebSocket streams (`WS /api/v1/ws/incidents`) until woken; free DB storage/connection caps apply. |
| **Tier 3 — Company Pilot / Production HA** | S3 + CloudFront or Cloudflare Pages (Frontend) + ECS Fargate / Cloud Run / Kubernetes (Backend) + Managed RDS Postgres 16 Multi-AZ | **\$65 – \$180 / mo** | Automated RDS snapshots, PITR WAL recovery, TLS termination, IAM secrets. **Limitation:** See architectural note below on multi-worker FastAPI rate limiting and WS tickets. |

*\*Estimates reflect typical public cloud list pricing ranges as of 2026 and vary by region, retention volume, and alert ingress rate.*

### Current Architectural Limitations to Account For
1. **Single Backend Worker (`UVICORN_WORKERS=1`) Default in Compose:**
   - Currently, `WebSocketManager` single-use WS tickets (`app/core/ws_manager.py`) and `SlidingWindowRateLimiter` (`app/core/rate_limit.py`) live in process memory, whereas incident/alert event fan-out uses PostgreSQL `LISTEN/NOTIFY`.
   - One async `uvicorn` worker sustains thousands of concurrent async requests/WebSockets on a pilot node cleanly. When scaling to **multiple backend containers/workers**, move WS ticket storage (`ws-ticket`) and rate-limiter counters into a shared **Redis** instance (or database table) so ticket creation and WS upgrades can hit different replicas.
2. **Database Role Separation:**
   - Apply [backend/scripts/init_db_roles.sql](../../backend/scripts/init_db_roles.sql) on managed PostgreSQL so migrations run with the schema-owner role (`alembic upgrade head`) while the runtime API uses a least-privilege application role restricted from DDL.

---

## 3. Hosting Setup by Component

### A. PostgreSQL 16 Hosting (Private Only)
1. Provision PostgreSQL 16 inside a private subnet / VPC (`Publicly Accessible = No`).
2. Enforce TLS connections (`sslmode=require` in `DATABASE_URL` when hosted externally).
3. Run least-privilege role setup ([backend/scripts/init_db_roles.sql](../../backend/scripts/init_db_roles.sql)) and tune `max_connections` (e.g., `100`–`200`) alongside SQLAlchemy pool sizes.
4. For administrative access (running `alembic` or `psql` from an ops workstation), tunnel via SSH bastion or private WireGuard/Tailscale rather than opening security groups to `0.0.0.0/0`.

### B. FastAPI Backend Hosting
1. Generate unique production secrets before boot — `APP_ENV=production` **fails closed** on startup (`backend/app/core/config.py`) if `JWT_SECRET_KEY`, `ENCRYPTION_KEY`, or `BOOTSTRAP_ADMIN_PASSWORD` retain example defaults or if `CORS_ORIGINS` contains `*`:
   ```bash
   # JWT signing secret (64 hex chars)
   openssl rand -hex 32

   # Fernet encryption key (for Slack webhook URLs & API HMAC secrets)
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

   # ECDSA P-256 VAPID keys for Web Push
   cd backend && uv run python -m app.cli generate-vapid
   ```
2. Set `TRUSTED_PROXY_CIDRS` to your Nginx/Cloudflare/ALB CIDR(s) so `get_client_ip()` accurately reads `X-Forwarded-For` without letting direct callers spoof client IPs.
3. Set `WEBHOOK_REQUIRE_HMAC=true` and `WEBHOOK_ALLOWED_CIDRS=<your-prometheus-egress-cidr>` when accepting webhooks outside a private VPN.
4. Deploy with [backend/Dockerfile](../../backend/Dockerfile); its entrypoint ([backend/docker-entrypoint.sh](../../backend/docker-entrypoint.sh)) automatically executes `alembic upgrade head` before starting `uvicorn` with `--proxy-headers` and `/health/live` health checks.

### C. Frontend Hosting (React + Workbox PWA)
- **Option 1 — Bundled Nginx / Docker (`infra/docker-compose.prod.yml`)**: Build arg `VITE_API_BASE_URL=/api/v1` and `VITE_WS_BASE_URL=` keep REST & WebSockets same-origin through Nginx (eliminating cross-origin cookie issues with rotating `HttpOnly` refresh tokens).
- **Option 2 — Split Static Edge Hosting (Cloudflare Pages / Netlify / CloudFront)**:
  - Build with `VITE_API_BASE_URL=https://api.example.com/api/v1` and `VITE_WS_BASE_URL=wss://api.example.com`.
  - Add `https://app.example.com` to backend `CORS_ORIGINS` (`Access-Control-Allow-Credentials: true` requires exact origin).
  - Configure SPA fallback rewrites (`/* -> /index.html` status `200`).
  - Enforce `Cache-Control: no-cache, no-store, must-revalidate` on `/sw.js` and `/manifest.webmanifest`, and long immutable caching on `/assets/*`.

---

## 4. Domain Configuration & HTTPS (TLS)

Both **Workbox Service Workers** and **VAPID Web Push** on Android Chrome and Desktop Chrome/Edge strictly require a **Trusted HTTPS origin** (except `localhost`).

1. Point DNS `A` / `AAAA` (or `CNAME`) records for `triage.yourcompany.com` to your VPS IP or reverse proxy/load balancer.
2. Issue certificates via **Let's Encrypt Certbot**:
   ```bash
   sudo certbot certonly --standalone -d triage.yourcompany.com
   mkdir -p infra/nginx/certs
   sudo cp /etc/letsencrypt/live/triage.yourcompany.com/fullchain.pem infra/nginx/certs/fullchain.pem
   sudo cp /etc/letsencrypt/live/triage.yourcompany.com/privkey.pem infra/nginx/certs/privkey.pem
   ```
3. Boot the production Compose overlay (`infra/nginx/nginx.prod.conf` enforces HTTP -> HTTPS redirect, TLS 1.2/1.3, HSTS, WebSocket `Upgrade`/`Connection` forwarding, and `2m` webhook body limit):
   ```bash
   docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml up -d --build
   ```
4. Update `.env`:
   - `CORS_ORIGINS=https://triage.yourcompany.com`
   - `DASHBOARD_BASE_URL=https://triage.yourcompany.com` (for Slack notification deep links)

---

## 5. Database Backups & Restore Verification

1. **Automated Daily `pg_dump` Backup (Docker VPS Example):**
   ```bash
   #!/bin/sh
   set -eu
   STAMP=$(date -u +"%Y%m%dT%H%M%SZ")
   BACKUP_DIR=/var/backups/intellitriage
   mkdir -p "$BACKUP_DIR"
   docker exec intellitriage-postgres \
     pg_dump -U "${POSTGRES_USER:-intellitriage}" -Fc "${POSTGRES_DB:-intellitriage}" \
     > "$BACKUP_DIR/intellitriage_${STAMP}.dump"
   # Retain 14 days locally; sync encrypted copies to S3/R2/B2 with server-side KMS
   find "$BACKUP_DIR" -name "*.dump" -mtime +14 -delete
   ```
2. **Periodic Restore Drill (Recommended Monthly):**
   ```bash
   pg_restore --clean --if-exists -U intellitriage -d intellitriage_restore_test \
     /var/backups/intellitriage/intellitriage_<STAMP>.dump
   ```
3. On managed cloud PostgreSQL (RDS / Cloud SQL / Neon), enable automated daily snapshots + Write-Ahead Log (WAL) Point-In-Time Recovery (PITR) >= 7–30 days.

---

## 6. Zero-Downtime / Controlled Application Updates

1. **Pre-flight backup:** Take a snapshot / `pg_dump` before schema migrations.
2. **Pull & inspect release:**
   ```bash
   git pull origin main
   ```
3. **Run schema migrations first:**
   ```bash
   docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
     run --rm -e RUN_SEED=false backend alembic upgrade head
   ```
4. **Rebuild & roll backend + frontend + nginx:**
   ```bash
   docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
     up -d --build backend frontend nginx
   ```
5. **PWA Client Updates:** When `frontend/dist/sw.js` changes on Nginx (`Cache-Control: no-store`), active Chrome/Edge desktop and Android PWA sessions automatically surface the in-app **Update App** toast (`onNeedRefresh` -> `SKIP_WAITING` + reload) without manual cache clearing.
6. **Post-deploy health verification:**
   ```bash
   curl -fsS https://triage.yourcompany.com/health/ready
   ```

---

## 7. Complete Environment Variable Reference

See [.env.example](../../.env.example) for baseline values:
- **Core / Security:** `APP_ENV`, `DEBUG`, `APP_NAME`, `LOG_LEVEL`, `JWT_SECRET_KEY`, `ENCRYPTION_KEY`, `ACCESS_TOKEN_EXPIRE_MINUTES`, `REFRESH_TOKEN_EXPIRE_DAYS`, `WS_TICKET_EXPIRE_SECONDS`
- **Database:** `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `DATABASE_URL`
- **Proxy / Network:** `CORS_ORIGINS`, `TRUSTED_PROXY_CIDRS`, `PROTECT_METRICS_IN_PRODUCTION`
- **Ingestion / Alertmanager:** `WEBHOOK_REQUIRE_HMAC`, `WEBHOOK_MAX_BODY_BYTES`, `WEBHOOK_HMAC_MAX_SKEW_SECONDS`, `WEBHOOK_RATE_LIMIT_PER_MIN`, `WEBHOOK_ALLOWED_CIDRS`
- **Notifications:** `DASHBOARD_BASE_URL`, `SLACK_WEBHOOK_URL`, `SLACK_DEFAULT_CHANNEL`, `SLACK_NOTIFY_MIN_SEVERITY`, `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT`
- **Engine Tuning:** `DEDUP_IGNORED_LABELS`, `DEDUP_WINDOW_SECONDS`, `DEDUP_FLAP_WINDOW_SECONDS`, `CORRELATION_DEFAULT_WINDOW_SECONDS`, `AUTO_RESOLVE_GRACE_SECONDS`, `ALERT_EVENTS_RETENTION_DAYS`
- **Bootstrap:** `BOOTSTRAP_ADMIN_EMAIL`, `BOOTSTRAP_ADMIN_NAME`, `BOOTSTRAP_ADMIN_PASSWORD` (rotate/disable `RUN_SEED` after initial boot!)


---

## 7. Windows PowerShell Quick-Start & Troubleshooting Guide

### Native Windows PowerShell Development Workflow

1. **Start PostgreSQL 16 (via Docker Compose or native Windows installer):**
   ```powershell
   docker compose -f infra\docker-compose.yml up -d postgres
   docker compose -f infra\docker-compose.yml ps
   ```
2. **Backend (PowerShell Terminal 1):**
   ```powershell
   cd backend
   uv venv --python 3.12
   uv sync --extra dev
   .\.venv\Scripts\alembic.exe upgrade head
   .\.venv\Scripts\python.exe -m app.cli seed
   .\.venv\Scripts\python.exe -m app.cli seed-demo
   .\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000 --reload
   ```
3. **Frontend PWA Dev Server (PowerShell Terminal 2):**
   ```powershell
   cd frontend
   npm install
   npm run dev
   ```
   Open `http://localhost:5173`.

### Full-Stack Docker Compose on Windows PowerShell

```powershell
Copy-Item .env.example .env
# Edit .env with unique 64-char JWT_SECRET_KEY, Fernet ENCRYPTION_KEY, strong BOOTSTRAP_ADMIN_PASSWORD,
# and ensure ALLOWED_HOSTS includes localhost,127.0.0.1,backend
docker compose -f infra\docker-compose.yml up -d --build
docker compose -f infra\docker-compose.yml ps
```

> **Windows Docker Check Notes:** Ensure Docker Desktop is running before invoking `docker compose`. Notice `infra\docker-compose.yml` binds PostgreSQL strictly to `127.0.0.1:5432` in dev and removes host port mappings completely via `ports: !reset []` on `intellitriage_internal` in `infra\docker-compose.prod.yml`.

### Common Troubleshooting

| Symptom | Root Cause | Resolution |
| --- | --- | --- |
| `HTTP 400: Invalid host header` on local or proxy requests | Host header not listed in `ALLOWED_HOSTS` (`TrustedHostMiddleware`) | Add the exact hostname (without scheme/port) to `ALLOWED_HOSTS` in `.env` (e.g., `localhost,127.0.0.1,backend,triage.company.com`). |
| `psql` / `pg_dump` not found in PowerShell | PostgreSQL runs inside Docker container rather than Windows `PATH` | Execute via `docker exec intellitriage-postgres pg_dump ...` or `docker exec -i intellitriage-postgres pg_restore ...`. |
| Windows IPv6 `localhost` hangs asyncpg / httpx | Local system proxy or `::1` vs `127.0.0.1` loopback resolution | Use `127.0.0.1` in `DATABASE_URL` / `TEST_DATABASE_URL` locally and pass `trust_env=False` (`httpx`) / `proxy=None` (`websockets`) in Python scripts. |
| WebSocket connects then closes `1008` | Ticket expired (`30s` TTL) or already consumed (`single-use`) | Ensure React strict-mode/reconnect obtains a fresh `POST /api/v1/auth/ws-ticket` before every WebSocket connection. |
| Production startup fails with `ValueError` | Safety validator caught dev defaults (`JWT_SECRET_KEY`, `ENCRYPTION_KEY`, `BOOTSTRAP_ADMIN_PASSWORD`, or `*` in `ALLOWED_HOSTS`/`CORS_ORIGINS`) when `APP_ENV=production` | Generate fresh production secrets and configure explicit allowed origins/hosts before starting Uvicorn in production. |
