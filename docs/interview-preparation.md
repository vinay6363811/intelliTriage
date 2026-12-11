# IntelliTriage Interview & Technical Presentation Guide

> **Integrity & Positioning Note:** All architecture explanations, symbol names, algorithms, and benchmark numbers below strictly describe the implemented IntelliTriage platform and executed verification runs. When presenting IntelliTriage in interviews or company pilot meetings, describe it accurately as an original, production-oriented DevOps incident engineering platform built for pilot evaluation — **do not claim existing production adoption at an external company**.

---

## 1. Resume Project Description (ATS-Friendly)

**IntelliTriage — Incident Triage, Alert Deduplication & Correlation Platform** *(Python FastAPI, React 19, TypeScript, PostgreSQL 16, WebSockets, Workbox PWA)*
- Engineered a full-stack DevOps incident management platform ingesting Prometheus Alertmanager v4 & generic JSON webhooks via scoped Bearer API keys, optional HMAC-SHA256 replay protection, and `Idempotency-Key` SHA-256 deduplication (`POST /api/v1/alerts/webhook`).
- Built deterministic alert fingerprinting (`compute_dedup_key`) and time-windowed dependency-aware correlation (`select_correlated_incident`), synchronized with PostgreSQL `pg_advisory_xact_lock` and partial unique indexes (`uq_alerts_active_dedup_key`) to collapse noisy repeat storms while preserving every `AlertEvent` audit record.
- Implemented multi-session real-time synchronization using short-lived single-use WebSocket tickets (`/api/v1/auth/ws-ticket`), PostgreSQL `LISTEN/NOTIFY` post-commit fan-out (`event_bus`), and stale-connection heartbeats (`WebSocketManager`).
- Built a cross-platform Desktop/Android Progressive Web App using Workbox InjectManifest (`src/sw.ts`) with strict `NetworkOnly` `/api/*` isolation (never caching tokens or incident records offline), `/offline.html` fallback, live app-update prompts, ECDSA VAPID Web Push, and deduplicated Slack Block Kit notifications.
- Hardened platform security with Argon2id password hashing, in-memory JWTs + rotating `HttpOnly` refresh cookies with reuse detection, 3-tier RBAC (`admin`, `responder`, `viewer`), fail-closed production startup guards, ReDoS silence regex validation, IP/email sliding-window rate limits, and immutable security audit logs.
- Benchmarked the ingestion/correlation engine on synthetic workloads up to 2,500 alerts (`100.0%` dedup and grouping accuracy, `0.0%` HTTP error rate) and live PostgreSQL 100-alert / 10x concurrent duplicate bursts alongside 97 passing backend tests (including 13 live PostgreSQL concurrency tests) and 34 passing frontend Vitest tests.

---

## 2. Elevator Pitch (2-Minute & 5-Minute Interview Walkthroughs)

### 2-Minute Summary
"Prometheus Alertmanager fires high volumes of duplicate and cascading symptom alerts during an outage — one exhausted PostgreSQL connection pool can trigger database alerts, HTTP 5xx spikes, and latency warnings across multiple upstream microservices simultaneously. I built **IntelliTriage** to turn those raw alert floods into quiet, actionable incidents across PC and Android.

Prometheus hits our FastAPI webhook endpoint (`POST /api/v1/alerts/webhook`), where each payload passes API key/HMAC auth, payload normalization, silence checking, and a deterministic SHA-256 fingerprint that ignores ephemeral replica labels like `prometheus_replica`. Using PostgreSQL transaction advisory locks (`pg_advisory_xact_lock`) and a partial unique index on active firing alerts, concurrent duplicate firings increment `occurrence_count` in place while preserving raw `alert_events` history.

Then our correlation engine links related alerts into a single incident using common cluster/service labels, registered service dependency edges, and sliding time windows. Post-commit, FastAPI publishes updates via PostgreSQL `LISTEN/NOTIFY` to authenticated WebSocket streams, fires deduplicated Slack Block Kit messages, and dispatches VAPID Web Push notifications. On the frontend, React 19 + Workbox PWA updates open desktop and Android browsers immediately without refresh while safely blocking live triage mutations whenever a device goes offline."

### Deep Request Lifecycle (To Whiteboard in 5 Minutes)
1. **Ingress (`api/v1/alerts.py` -> `deps.py` -> `webhooks.py`):** Verify CIDR allowlist, 2 MB body cap, Bearer API key hash lookup (`ApiKey.scopes` includes `ingest:alerts`), rate limiter, optional HMAC-SHA256 timestamp skew check (`X-IntelliTriage-Signature`), then adapt Prometheus v4 vs generic JSON via `adapt_webhook_payload`.
2. **Idempotency & Locking (`services/ingestion_service.py`):** Lock on `Idempotency-Key` if provided (returning `409 Conflict` if reused with a mismatched SHA-256 payload digest), then acquire deterministic `pg_advisory_xact_lock(hashtext(:key))` locks per dedup/correlation key to prevent TOCTOU race conditions.
3. **Deduplication & Correlation (`deduplication_service.py`, `correlation_service.py`):**
   - Active firing dedup match inside `DEDUP_WINDOW_SECONDS` -> update `occurrence_count`, record `AlertEvent(event_type="deduplicated")`.
   - Expired dedup window -> close/mark old alert `"expired"`, open new firing alert while preserving history.
   - New firing alert -> match open incidents by rule key, same service + cluster + env, shared infra host, or 1-hop `ServiceDependency` graph within `time_window_seconds`, compute severity & priority (`P1=100`..`P4=25`), link via `incident_alerts`, and compute root-cause hypotheses (`build_root_cause_hypotheses`).
4. **Post-Commit Fan-Out:** Push SSE/WS deltas (`event_bus` -> `ws_manager`), schedule fresh-session `BackgroundTasks` for Web Push (`dispatch_push_for_incident` filtering user preferences `min_severity` & `notify_on_resolved`) and Slack (`dispatch_slack_for_incident` deduplicated by `dedup_tag`).

---

## 3. Database Questions & Code-Backed Answers

**Q1: How do you prevent race conditions when Alertmanager HA replicas deliver the same alert concurrently?**  
- **Code Reference:** [ingestion_service.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/app/services/ingestion_service.py) (`_acquire_advisory_lock`) & [alert.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/app/models/alert.py) (`uq_alerts_active_dedup_key`).  
- **Answer:** We apply defense-in-depth at both the transaction and constraint levels. First, every transaction acquires a deterministic PostgreSQL transaction-scoped advisory lock (`SELECT pg_advisory_xact_lock(hashtext(:lock_key))`) ordered consistently on the batch keys so two workers cannot simultaneously execute check-then-insert on the same `dedup_key` or `correlation_key`. Second, `alerts` enforces a partial unique index `uq_alerts_active_dedup_key` (`WHERE status = 'firing'`), guaranteeing at the storage engine level that at most one active firing row exists per `dedup_key` while still allowing historical `resolved` and `expired` alert rows to remain intact.

**Q2: Why did you replace a unique active index on `incidents.correlation_key` in migration `0003`?**  
- **Code Reference:** [0003_correlation_and_dependencies.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/alembic/versions/0003_correlation_and_dependencies.py) & [incident.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/app/models/incident.py) (`ix_incidents_corr_lookup`).  
- **Answer:** Scenario 4 of incident correlation requires alerts arriving *outside* the configured correlation time window (e.g., > 30 minutes later) for the same service/cluster to open a separate incident rather than silently appending forever to a lingering incident. A global active unique index on `correlation_key` prevented two open incidents with the same `correlation_key`. Dropping `uq_incidents_active_correlation_key` in favor of a composite descending lookup index `ix_incidents_corr_lookup (correlation_key, status, last_alert_at DESC)` lets us evaluate recency accurately in O(log N) while keeping `pg_advisory_xact_lock` serialization.

**Q3: What is the difference between `alerts`, `alert_events`, and `incident_alerts`?**  
- **Answer:** `alerts` holds the current stateful entity for each alert lifecycle instance (tracking `occurrence_count`, `first_seen_at`, `last_seen_at`, `is_flapping`, and JSONB labels indexed with GIN `jsonb_path_ops`). `alert_events` is an append-only audit stream capturing every incoming webhook hit (`received`, `deduplicated`, `reopened`, `resolved`, `suppressed`, `noop_resolved`) so duplicate alert history is never lost. `incident_alerts` is an explicit join table storing `correlation_reason` and `correlation_score` explaining *why* an alert was grouped into an incident (and supporting manual incident split/merge operations).

---

## 4. API & Security Questions

**Q4: Why use short-lived WebSocket tickets (`/api/v1/auth/ws-ticket`) instead of passing JWTs in the WebSocket URL query string?**  
- **Code Reference:** [ws_manager.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/app/core/ws_manager.py), [auth.ts](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/frontend/src/api/auth.ts).  
- **Answer:** Browser `new WebSocket(url)` cannot easily send custom `Authorization` headers, and putting a bearer JWT directly in `?token=...` leaks credentials into reverse-proxy access logs, browser history, and APM traces. Instead, the client uses its in-memory JWT to call `POST /api/v1/auth/ws-ticket` over HTTPS, receives a random `secrets.token_urlsafe(32)` ticket expiring in 60s (`WS_TICKET_EXPIRE_SECONDS`), and immediately consumes/burns that single-use ticket on WebSocket handshake (`consume_ticket` pops atomically under an async lock).

**Q5: How do you protect refresh tokens and prevent secret leakage in API errors?**  
- **Code Reference:** [auth.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/app/api/v1/auth.py), [auth_service.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/app/services/auth_service.py), [exceptions.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/app/core/exceptions.py).  
- **Answer:** Access tokens live only in JavaScript memory (`useAuthStore` in Zustand — never `localStorage`), while refresh tokens are stored as SHA-256 digests in PostgreSQL (`refresh_tokens`) and transmitted in `HttpOnly`, `SameSite=Lax` cookies (`Secure` outside local HTTP dev). Each refresh rotates the token; replaying a revoked/used token revokes the user's entire token family (`reuse detection`), and role/status/password changes invalidate all active refresh sessions. On the error boundary, FastAPI's HTTP 422 handler strips raw `"input"` values so invalid passwords/secrets are never echoed back, and an unhandled catch-all 500 handler returns an opaque error code without Python/SQL tracebacks.

**Q6: How did you prevent IP-spoofing bypasses on rate limiting?**  
- **Code Reference:** [deps.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/app/api/deps.py) (`get_client_ip`).  
- **Answer:** Directly trusting `X-Forwarded-For` allows attackers to forge `127.0.0.1` per login request to bypass brute-force rate limits. `get_client_ip` checks the direct TCP peer (`request.client.host`) against `TRUSTED_PROXY_CIDRS` first and only honors `X-Forwarded-For` / `X-Real-IP` when the connection originates from a trusted reverse proxy. Login endpoints enforce dual rate limits on both `(client_ip)` and `(normalized_email)`.

---

## 5. Python & FastAPI Questions

**Q7: Why do `BackgroundTasks` handlers open a fresh `AsyncSession` via `get_session_factory()` instead of receiving the route's `db: AsyncSession` dependency?**  
- **Code Reference:** [webhooks.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/app/api/v1/webhooks.py) (`_dispatch_push_background`).  
- **Answer:** FastAPI cleans up request-scoped generator dependencies (`get_db`) as soon as the HTTP response is sent, closing/rolling back that session before `BackgroundTasks` execute. Reusing the request session in a background task raises `Session is closed` or detached-instance errors and stalls webhook callers on external Slack/VAPID network latency. Spawning a new session from `get_session_factory()` inside `_dispatch_push_background` keeps ingestion fast while letting Slack & Web Push run safely post-commit.

**Q8: How do you handle `APP_ENV=production` secret misconfiguration?**  
- **Code Reference:** [config.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/app/core/config.py).  
- **Answer:** Pydantic `Settings` validates startup invariants fail-closed: `*` wildcard `CORS_ORIGINS` is rejected everywhere when paired with credentialed requests, and when `is_production` is true, startup refuses to boot if `JWT_SECRET_KEY`, `ENCRYPTION_KEY`, or `BOOTSTRAP_ADMIN_PASSWORD` match known `.env.example` defaults or lack entropy.

---

## 6. Algorithms & System Design Questions

**Q9: How does deduplication preserve accuracy across Alertmanager HA replicas without deleting alert history?**  
- **Code Reference:** [deduplication_service.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/app/services/deduplication_service.py).  
- **Answer:** Before hashing, `canonicalize_labels` strips volatile keys configured in `DEDUP_IGNORED_LABELS` (`prometheus_replica`, `replica`, `receive`) and sorts remaining keys deterministically (`sort_keys=True`). `compute_dedup_key` hashes `(source, fingerprint, service, instance, alert_type, canonical_labels)` into a `dedup_key`. When a repeat alert arrives inside `DEDUP_WINDOW_SECONDS`, we update `occurrence_count += 1` and `last_seen_at` on the active row and append an `AlertEvent(event_type="deduplicated")` row—achieving 100% duplicate collapse without deleting audit history.

**Q10: How does incident correlation avoid grouping unrelated alerts that simply happen at the same time?**  
- **Code Reference:** [correlation_service.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/app/services/correlation_service.py) (`select_correlated_incident`).  
- **Answer:** Timestamp proximity is only a *pre-condition* (within `time_window_seconds`), never sufficient by itself. Candidate open incidents must share at least one structural signal: (a) matching explicit `CorrelationRule.match_labels` and `group_by_keys`, (b) identical service + env + cluster (`score=100`), (c) identical non-empty infrastructure host (`instance`/`node`/`host`, `score=85`), or (d) an explicit upstream/downstream edge in `service_dependencies` within the same `env`/`cluster` (`score=80`). Alerts on unrelated services on different hosts with no dependency edge stay separated into distinct incidents even if fired in the exact same millisecond.

**Q11: What happens to your current architecture if you scale the backend horizontally from 1 worker to 5 containers behind a load balancer?**  
- **Answer:** PostgreSQL `LISTEN/NOTIFY` (`event_bus`) and advisory locks (`pg_advisory_xact_lock`) already work natively across multiple backend processes. However, `ws_manager._tickets` and `rate_limiter._events` are currently in-process Python dictionaries/deques, so we intentionally default Docker Compose to `UVICORN_WORKERS=1`. To scale across N backend pods safely without sticky sessions, step one is backing `issue_ticket`/`consume_ticket` (atomic `GETDEL`) and `SlidingWindowRateLimiter` (atomic `INCR`+`EXPIRE` Lua script) with **Redis**.

---

## 7. Real Debugging Scenarios From This Build

**Q12: Tell me about a non-obvious database migration bug you caught and how you diagnosed it.**  
- **Problem:** `SQLAlchemy` `MetaData` was configured with `POSTGRES_NAMING_CONVENTION` (`"ck": "ck_%(table_name)s_%(constraint_name)s"`), while Alembic migrations `0003`, `0004`, and `0005` called `op.drop_constraint("ck_alerts_valid_alert_status", ...)` passing the *already-prefixed* name instead of `"valid_alert_status"`.  
- **Diagnosis:** Running static offline SQL generation (`alembic upgrade head --sql`) revealed Alembic applying the convention prefix a *second* time (`ALTER TABLE alerts DROP CONSTRAINT ck_alerts_ck_alerts_valid_alert_status;`), which would crash against live PostgreSQL.  
- **Fix:** Switched all `op.drop_constraint(...)` names to unprefixed logical constraint identifiers and verified full round-trip DDL via both `alembic upgrade head --sql` and `alembic downgrade head:base --sql`.

**Q13: How does the PWA Service Worker (`src/sw.ts`) handle offline mode safely for a multi-tenant DevOps security console?**  
- **Problem:** Aggressive Service Worker caching of `/api/v1/incidents` or authentication responses risks leaving stale triage state or sensitive operational data inside browser Cache Storage after logout.  
- **Design Decision:** Workbox ([sw.ts](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/frontend/src/sw.ts)) enforces strict `NetworkOnly` for all `/api/*`, `/health/*`, and `/metrics` requests so API data and tokens never persist into Cache Storage, precaches static assets + [`offline.html`](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/frontend/public/offline.html) for navigation fallback, and pairs with `queries: { networkMode: "offlineFirst" }` plus explicit `useUIStore.isOffline` banners and disabled mutation controls in [App.tsx](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/frontend/src/app/App.tsx).

**Q14: How did you prevent ReDoS attacks on admin-editable Silence regex patterns?**  
- **Code Reference:** [alert.py](file:///C:/Users/vinay/.gemini/antigravity/scratch/intellitriage/backend/app/schemas/alert.py).  
- **Answer:** Bounded regex length and rejected nested-quantifier catastrophic backtracking patterns in Pydantic schema validators before persisting `SilenceRule` matchers.
