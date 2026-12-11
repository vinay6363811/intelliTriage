# IntelliTriage Monitoring & Notification Integrations

IntelliTriage integrates directly with **Prometheus Alertmanager** for alert ingestion, deduplication, and correlation, and with **Slack** for incident triage notifications.

---

## 1. Prometheus & Alertmanager Integration

### Webhook Connection Instructions

1. Sign in as an **Org Admin** and open **API Integrations -> Prometheus** to create/rotate organization-scoped webhook credentials (or use **API Keys** for legacy key compatibility).
2. Create an API key scoped to `ingest:alerts` (enable HMAC signing if setting `WEBHOOK_REQUIRE_HMAC=true`).
3. Configure Prometheus Alertmanager to send Webhook v4 payloads to either the legacy organization-routed endpoint or the explicit organization slug endpoint:

```text
POST http://<INTELLITRIAGE_HOST>/api/v1/webhooks/prometheus/<org_slug>
# Legacy compatible path (organization inferred strictly from API key):
# POST http://<INTELLITRIAGE_HOST>/api/v1/alerts/webhook
Authorization: Bearer <INTELLITRIAGE_API_KEY>
X-Alert-Source: prometheus
Content-Type: application/json
```

### Configuration Example (`alertmanager.yml`)

```yaml
global:
  resolve_timeout: 5m

route:
  receiver: "intellitriage-webhook"
  group_by: ["alertname", "service", "cluster"]
  group_wait: 10s
  group_interval: 30s
  repeat_interval: 15m

receivers:
  - name: "intellitriage-webhook"
    webhook_configs:
      - url: "http://localhost:8000/api/v1/alerts/webhook"
        send_resolved: true
        http_config:
          authorization:
            type: Bearer
            credentials: "<INTELLITRIAGE_API_KEY>"
```

### Alertmanager v4 Payload Mapping

| Prometheus / Alertmanager Field | IntelliTriage Field | Purpose |
| --- | --- | --- |
| `labels.alertname` | `alert_name` | Canonical alert identifier |
| `labels.severity` | `severity -> P1..P4` | Normalized severity & priority (`critical`/`page` -> `P1`, `high` -> `P2`, `warning` -> `P3`, `info` -> `P4`) |
| `labels.service` / `job` | `service_id` & correlation key | Maps alert to Service Catalog and dependency correlation |
| `labels.instance` / `pod` | `dedup_key` | Distinguishes per-host/pod alerts vs duplicates |
| `annotations.summary` / `description` | `incident.title` / `summary` | Human-readable triage summary |
| `annotations.runbook_url` | `annotations.runbook_url` | Sanitized `http`/`https` link shown in Incident Details |
| `startsAt` / `endsAt` | `starts_at` / `ends_at` | UTC time window proximity and automatic resolution |
| `fingerprint` | `fingerprint` / `dedup_key` | Preserves occurrence & duplicate counts without discarding alert history |

### Prometheus Metrics Scraping (`prometheus.yml`)

IntelliTriage exposes Prometheus metrics at `GET /metrics`:

```yaml
scrape_configs:
  - job_name: "intellitriage-backend"
    metrics_path: "/metrics"
    static_configs:
      - targets: ["localhost:8000"]
```

### Connection Status & Live Verification

- Check **API Integrations -> Prometheus** or call `GET /api/v1/integrations/status` to inspect:
  - `status`: `"unconfigured"` (no active API keys), `"ready"` (API key active, awaiting alerts), or `"connected"` (Prometheus alerts persisted).
  - `active_api_keys`, `ingested_alerts`, and `last_received_at`.
- Use **Test Prometheus Webhook** in the Prometheus tab or run presets in **Alert Simulator** to verify end-to-end ingestion through `POST /api/v1/alerts/webhook`.

---

## 2. Slack Incident Notifications

### Included Incident Fields

Every Slack Block Kit message produced by `build_slack_incident_payload` contains:

1. **Incident ID** (`#incident_number` + short UUID prefix)
2. **Severity & Status** (`P1`–`P4` / `triggered`, `acknowledged`, `investigating`, `resolved`)
3. **Affected Services** (deduplicated sorted service slugs)
4. **Alert Count** (`firing_alert_count` firing / `alert_count` total)
5. **Incident Details** (title and summary)
6. **Dashboard Link** (interactive Block Kit button opening `${DASHBOARD_BASE_URL}/incidents/<incident_id>`)

### Setup Options

**Option A — Admin UI (Encrypted Database Storage):**
Open **API Integrations -> Slack**, paste your Slack Incoming Webhook URL (`https://hooks.slack.com/services/...`), choose a channel (default `#incidents`), minimum severity (`P1`–`P4`), and notification lifecycle preferences (`Incident Created / Critical`, `Incident Escalated`, `Incident Acknowledged`, `Incident Resolved`), then click **Save Slack Config**. URLs are encrypted at rest with Fernet before storing in PostgreSQL (`integration_configs`), validated strictly against HTTPS + SSRF protections (`SLACK_ALLOWED_HOSTS=hooks.slack.com,hooks.slack-gov.com`), and never returned in full after saving (only a masked host summary is shown).

**Option B — Environment Variables:**
Set the following in `.env`:

```env
SLACK_WEBHOOK_URL=https://hooks.slack.com/services/T000/B000/XXXX
SLACK_DEFAULT_CHANNEL=#incidents
SLACK_NOTIFY_MIN_SEVERITY=P2
SLACK_ALLOWED_HOSTS=hooks.slack.com,hooks.slack-gov.com
DASHBOARD_BASE_URL=http://localhost:5173
```

### Delivery Guarantees, Retries & Duplicate Prevention

- **Supported Lifecycle Triggers:** Slack notifications fire automatically on `created` (including critical `P1` incidents), `escalated`, `acknowledged`, and `resolved` (both manual UI/API resolution and background auto-resolve) whenever the corresponding preference toggle and severity threshold match.
- **Transient Retries & Timeouts:** Outbound Slack requests disable redirects (`follow_redirects=False`), enforce a `5.0s` timeout, and retry transient `429` / `5xx` / transport errors up to 3 attempts with exponential backoff (`0.25s`, `0.5s`) recorded in `notification_logs.attempt_count`.
- **Duplicate Suppression:** Before sending an automated message, `dispatch_slack_for_incident` computes:

```text
slack:{incident_id}:{event_type}:{severity}
```

and checks `notification_logs` (`channel = 'slack'`, `status = 'sent'`). Duplicates are suppressed cleanly with `mode = "deduplicated"`.
- **Live Delivery Telemetry:** `GET /api/v1/integrations/slack/deliveries` exposes recent sanitized delivery attempts (status, attempts, incident ID, timestamp, scrubbed error summary) and refreshes over the shared Phase 6 WebSocket (`slack.delivery.updated`).

### Simulator Mode When Credentials Are Missing

If no Slack webhook URL is configured (or the integration is disabled):
- **API Integrations -> Slack** displays a configuration guide instead of attempting broken external requests.
- Clicking **Simulate Slack Notification** calls `POST /api/v1/integrations/slack/simulate`, logs an audit/simulation entry (`status = 'simulated'`), and previews the full Block Kit payload (`Incident ID`, `Severity`, `Affected Services`, `Alert Count`, `Incident Details`, `Dashboard Link`) directly in the UI.
- Clicking **Send Test Delivery** (`POST /api/v1/integrations/slack/test`) performs live HTTPS delivery when Slack credentials are active, or safely returns `mode: "simulated"` when credentials are absent.
