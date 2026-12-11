# IntelliTriage Security Architecture & Company Administration Guide

This document describes IntelliTriage's security controls and how a company administrator provisions users, manages RBAC roles, rotates secrets and API keys, enforces database least-privilege access, and monitors the security audit log.

---

## 1. Authentication & Session Management

- **Password Hashing**: Passwords are hashed using **Argon2id** (`pwdlib` + `argon2-cffi`) — never stored or logged in plaintext.
- **Password Policy**: New passwords and password resets must be at least **10 characters** long, avoid common passwords, include uppercase + lowercase + digit characters, and include either a special character or >= 14 characters.
- **Short-Lived JWT Access Tokens**: `POST /api/v1/auth/login` issues an HS256 JWT (default 15-minute expiry) kept strictly in memory in the React store (`useAuthStore`) — never persisted in `localStorage`.
- **Rotating HttpOnly Refresh Cookie**: Refresh tokens are cryptographically random (`secrets.token_urlsafe(32)`), stored hashed (SHA-256) in PostgreSQL (`refresh_tokens`), and scoped to `/api/v1/auth` with `HttpOnly`, `SameSite=Lax`, and `Secure=true` in production.
- **Token Family Reuse Detection**: Reusing an already rotated refresh token revokes the entire `token_family_id` and records `auth.refresh_reuse_detected` in `audit_logs`.
- **Session Revocation Events**:
  - `POST /api/v1/auth/logout` revokes the token family and writes an `auth.logout` audit entry.
  - `POST /api/v1/auth/change-password` verifies the current password via Argon2id, updates `password_hash`, and revokes all active refresh sessions.
  - Changing a user's `role`, setting `is_active=false`, or resetting a password automatically revokes all active refresh tokens for that user.

---

## 2. Organization-Scoped Role-Based Access Control (RBAC)

IntelliTriage derives an authoritative `TenantContext` on every authenticated request (`require_tenant_roles(...)`, never trusting client-supplied `organization_id`) and enforces three tenant roles (`org_admin`, `engineer`, `viewer`; mapped cleanly from legacy aliases `admin`/`responder`/`viewer`):

| Capability | `org_admin` (`admin`) | `engineer` (`responder`) | `viewer` (Read-Only) |
| --- | --- | --- | --- |
| View org incidents, alerts, analytics, service health, teams, escalation policies | Yes | Yes | Yes |
| Acknowledge, investigate, resolve, reopen, comment, assign, merge, split incidents | Yes | Yes | **403 Denied** |
| Create/expire maintenance silences & run Alert Simulator / Slack Test | Yes | Yes | **403 Denied** |
| View org user directory for incident assignment | Yes | Yes | **403 Denied** |
| Invite/remove org members, manage roles, legacy `/users` admin controls | Yes | **403 Denied** | **403 Denied** |
| Manage Prometheus credentials & Slack integration secrets | Yes | **403 Denied** | **403 Denied** |
| Manage Services, On-Call Teams/Rosters, Dependencies, Escalation Policies & Correlation Rules | Yes | **403 Denied** | **403 Denied** |
| Inspect Security Audit Logs (`GET /api/v1/audit-logs`) | Yes | **403 Denied** | **403 Denied** |
| Execute DB diagnostic write probe (`POST /health/db-test`) | Yes | **403 Denied** | **403 Denied** |

### Admin Self-Lockout Protections

- An administrator **cannot** deactivate their own account (`is_active=false` returns `409 Conflict`).
- The backend **forbids** demoting or deactivating the last active `admin` user (`409 Conflict`), ensuring a company never loses administrative recovery.

---

## 3. Company Administrator Guide: Managing Users & Permissions

### Initial Bootstrap Admin

On first deployment, seed the initial administrator account:
```bash
cd backend
.venv\Scripts\python.exe -m app.cli seed
```
Before starting in `APP_ENV=production`, override `BOOTSTRAP_ADMIN_EMAIL` and `BOOTSTRAP_ADMIN_PASSWORD` in `.env` — production boot refuses default bootstrap credentials.

### Provisioning & Updating Users (Admin UI)

1. Sign in as an `admin` and open **Users & Access** (`/users`).
2. **Create User**: Enter work email, full name, strong initial password, and select role (`responder`, `viewer`, or `admin`), then click **Create**.
3. **Modify Role**: Use the role dropdown beside any user to promote or demote between `admin`, `responder`, and `viewer`. Existing refresh tokens are revoked automatically on role change.
4. **Reset Password**: Click **Reset Password** on any user row, supply a temporary strong password, and save (revokes active sessions and logs an audit entry without recording plaintext secrets).
5. **Disable Access Immediately**: Click **Disable** to set `is_active=false` and revoke active refresh sessions cleanly when an engineer leaves on-call rotation or offboards.
6. **Self-Service Rotation**: Any user can update their own password using the **Change Your Password** form in **Users & Access**.

---

## 4. API Keys, Webhooks, Push Subscriptions & Secret Management

- **Webhook Authentication**: `POST /api/v1/alerts/webhook` and `/api/v1/webhooks/prometheus` require a valid active `Bearer` API key with `ingest:alerts` scope (SHA-256 hashed in `api_keys`), optional HMAC-SHA256 replay-protected signatures (`X-IntelliTriage-Signature` + `X-IntelliTriage-Timestamp`), optional IP allowlisting (`WEBHOOK_ALLOWED_CIDRS`), and strict payload size limits (`2 MiB`).
- **Encryption at Rest**: HMAC secrets and Slack Incoming Webhook URLs (`integration_configs`) are encrypted at rest with **Fernet** (`ENCRYPTION_KEY`) before persisting to PostgreSQL.
- **Web Push Security**: `VAPID_PRIVATE_KEY` stays strictly on the FastAPI backend. Users can only list, update preferences (`PATCH /api/v1/push/subscriptions/{id}`), or delete (`DELETE /api/v1/push/subscriptions/{id}`) subscriptions matching their own `user_id`.
- **Fail-Closed Production Validation**: In `APP_ENV=production`, `Settings` refuses startup if `JWT_SECRET_KEY`, `ENCRYPTION_KEY`, or `BOOTSTRAP_ADMIN_PASSWORD` use development defaults or if `CORS_ORIGINS` contains `*`.
- **Zero Secrets in Frontend**: Vite builds expose only `VITE_API_BASE_URL` and `VITE_WS_BASE_URL`; JWT signing keys, Fernet keys, database URLs, and VAPID private keys never enter frontend bundles.

---

## 5. Rate Limiting, Proxy Anti-Spoofing, CORS & Safe Errors

- **Sliding-Window Rate Limiting**:
  - `POST /api/v1/auth/login`: max 15/min per IP and 10/min per email address.
  - `POST /api/v1/auth/refresh`: max 30/min per IP.
  - `POST /api/v1/alerts/webhook`: configurable per-key limit (`WEBHOOK_RATE_LIMIT_PER_MIN`).
  - Test/simulator endpoints (`/webhooks/simulate`, `/integrations/slack/*`, `/push/test`): per-user limits.
- **Trusted Proxy IP Extraction**: `X-Forwarded-For` and `X-Real-IP` headers are ignored unless `request.client.host` is inside `TRUSTED_PROXY_CIDRS`, blocking rate-limit and IP-allowlist spoofing.
- **CORS & Security Headers**: Explicit `CORS_ORIGINS` allowlist (`*` prohibited), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, `Content-Security-Policy`, `Cache-Control: no-store` on `/api/*`, and `Strict-Transport-Security` in production.
- **Error Sanitization & Production Docs**:
  - Pydantic 422 handlers strip raw `"input"` values so failed logins/user mutations never echo passwords.
  - Unhandled exceptions return a generic `500 internal_error` JSON payload with `request_id` (full trace logged privately on the server).
  - `/docs`, `/redoc`, and `/openapi.json` are disabled automatically in production; `/metrics` requires a valid JWT or active API key in production when `PROTECT_METRICS_IN_PRODUCTION=true`.

---

## 6. Database Least-Privilege Permissions

Run [`backend/scripts/init_db_roles.sql`](../backend/scripts/init_db_roles.sql) during PostgreSQL provisioning to split DDL from DML:
- `intellitriage_migrator`: Used only during `alembic upgrade head` deployments (`CREATE` on schema `public`).
- `intellitriage_app`: Used by FastAPI runtime (`NOSUPERUSER NOCREATEDB NOCREATEROLE`), granted only `SELECT, INSERT, UPDATE, DELETE` on tables and `USAGE, SELECT` on sequences — unable to run `DROP`, `TRUNCATE`, or `ALTER TABLE`.


---

## 7. Phase 9–10 Defense-in-Depth Hardening Summary

Additional security controls audited and verified prior to release:

- **Host Header Protection (`TrustedHostMiddleware`):** FastAPI rejects spoofed `Host` headers outside the comma-separated `ALLOWED_HOSTS` allowlist (production startup fails closed if `*` is present).
- **Strict HMAC Replay Timestamp Requirement:** When `WEBHOOK_REQUIRE_HMAC=true` or `X-IntelliTriage-Signature` is supplied, `X-IntelliTriage-Timestamp` is mandatory and verified against `WEBHOOK_HMAC_MAX_SKEW_SECONDS` (`300s` default).
- **Fail-Closed `/metrics` Guard & Reverse Proxy Block:** When `APP_ENV=production` and `PROTECT_METRICS_IN_PRODUCTION=true`, `/metrics` requires a valid active Bearer API key with the `metrics:read` scope (ignoring expired keys or `ADMIN` fallback), while `infra/nginx/nginx.prod.conf` explicitly returns `403` on `/metrics`.
- **Memory-Only Browser Secrets:** Both JWT `accessToken` and interactive simulator Bearer credentials (`simulatorApiKey`) are kept strictly in in-memory Zustand state (`useAuthStore` / Alert Simulator page state) — never `localStorage`, `sessionStorage`, or `Cache Storage`.
- **Offline API Non-Caching (`NetworkOnly`):** Workbox (`frontend/src/sw.ts`) forces `NetworkOnly` on `/api/*`, `/health/*`, and `/metrics` so incident titles, alert payloads, and tokens cannot remain readable in Cache Storage offline.
- **Nginx TLS & Content Security Policy:** Production proxy (`infra/nginx/nginx.prod.conf`) enforces TLS 1.2/1.3, HSTS, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, `Permissions-Policy`, and strict `Content-Security-Policy` (`frame-ancestors 'none'; object-src 'none'`).
