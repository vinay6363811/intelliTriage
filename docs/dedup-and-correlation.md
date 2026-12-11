# IntelliTriage Duplicate Detection & Incident Correlation Algorithms

## Part A: Duplicate Alert Detection

### Fingerprint & `dedup_key` Computation
For every normalized alert (`source`, `labels`, `fingerprint`), `compute_dedup_key` constructs a deterministic SHA-256 digest over:
1. `source` (e.g. `prometheus`, `custom-monitor`)
2. Explicit `fingerprint` (if supplied)
3. `service` / `app`
4. `instance` / `pod` / `host`
5. `alert_type` (explicit `labels.alert_type` or inferred from `alertname`: `cpu`, `memory`, `latency`, `error_rate`, `disk`, `database`, `availability`)
6. Sorted identifying `labels` stripped of ephemeral keys (`DEDUP_IGNORED_LABELS`: `prometheus_replica`, `replica`, `receive`)

### Configurable Time Window & History Preservation
`evaluate_dedup_decision` compares `incoming_time - existing_alert.last_seen_at` against `DEDUP_WINDOW_SECONDS` (default `3600s`):
- **Within window (`elapsed <= DEDUP_WINDOW_SECONDS`)**: Keeps the original `alerts` row intact, increments `occurrence_count += 1`, updates `last_seen_at` (preserving `first_seen_at`), and appends an immutable `alert_events(event_type='deduplicated')` record containing the raw delivery payload. **No duplicate alerts are ever deleted.**
- **Outside window (`elapsed > DEDUP_WINDOW_SECONDS`)**: Transitions the stale firing alert to `status='expired'` (preserving its full row and event history) and creates a fresh active `alerts` row for the new window.

---

## Part B: Multi-Signal Incident Correlation

`select_correlated_incident` prevents alert storms from splitting into dozens of tickets while **refusing to group unrelated services merely because they fire at the same time**:

1. **Time Proximity Filter**: Filters candidate open incidents (`triggered`, `acknowledged`, `investigating`) to those where `|incoming_time - candidate.last_alert_at| <= time_window_seconds` (`1800s` default).
2. **Tier 1 — Custom Rule / Common Service / Common Namespace (`score=95`)**: Matches open incidents sharing the exact `correlation_key` (`rule:<id>:...` or `default:<env>:<cluster>:svc=<service>`).
3. **Tier 2 — Service Dependencies (`score=85`)**: Consults `service_dependencies` (`(service_a, service_b)`). If `checkout-api` depends on `postgres-primary`, an API latency alert on `checkout-api` correlates with an active CPU/memory incident on `postgres-primary` in the same `env` and `cluster` inside the correlation window.
4. **Tier 3 — Common Infrastructure (`score=80`)**: Matches open incidents sharing the exact physical host/node (`labels.node` or `labels.host`) within the same `env` and `cluster`.
5. **Relational Linkage (`incident_alerts`)**: Persists `(incident_id, alert_id, correlation_reason, correlation_score)` alongside `alerts.incident_id` so every correlation decision is auditable.

---

## Controlled Scenario Walkthroughs

- **Scenario 1 (10 Identical Alerts)**: All 10 alerts compute identical `dedup_key` within `DEDUP_WINDOW_SECONDS`. Result: `1` Alert (`occurrence_count=10`, `duplicate_count=9`), `1` Incident, `10` preserved `AlertEvent` rows.
- **Scenario 2 (CPU, Memory & API Latency across Related Services)**: CPU + Memory alerts on `postgres-primary` (common service/infra) + `HighAPILatency` on dependent `checkout-api` (`checkout-api -> postgres-primary` edge) inside `1800s`. Result: all 3 link to `1` Incident (`common_service` + `service_dependency`).
- **Scenario 3 (Unrelated Services at Same Timestamp)**: `media-transcoder` and `search-indexer` fire 5s apart in `prod/us-east-1` with no dependency edge and different services/hosts. Result: `2` separate Incidents.
- **Scenario 4 (Alert Outside Correlation Window)**: Alert 1 fires on `checkout-api` at `t0`; Alert 2 fires on `checkout-api` at `t0 + 3600s` (> `1800s` window). Result: `2` separate Incidents.
- **Scenario 5 (Repeated Webhook Delivery)**: Re-sending the same webhook with `Idempotency-Key` replays cached `200` (`idempotent_replay=True`); re-sending without `Idempotency-Key` deduplicates via `dedup_key` (`occurrence_count += 1`, `0` new incidents/alerts).
