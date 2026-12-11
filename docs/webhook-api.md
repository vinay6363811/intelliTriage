# IntelliTriage Alert Webhook Ingestion API

## Primary Ingestion Endpoint

`POST /api/v1/alerts/webhook`

Accepts both **Prometheus Alertmanager Webhook v4** batches (normalized via `PrometheusAlertmanagerAdapter`) and **Generic JSON Alert** payloads (single object or `{"source": "...", "alerts": [...]}` normalized via `GenericAlertAdapter`).

> Legacy/explicit Prometheus compatibility endpoint `POST /api/v1/webhooks/prometheus` shares the exact same ingestion pipeline.

---

## Authentication & Request Headers

| Header | Required | Purpose |
| :--- | :--- | :--- |
| `Content-Type` | Yes | Must be `application/json`. |
| `Authorization` | Yes | `Bearer <API_KEY>` (scoped with `ingest:alerts`, stored as SHA-256 hash in `api_keys`). |
| `X-IntelliTriage-Signature` | Optional / Prod | `sha256=<hmac_hex>` over `<timestamp>.` + raw request bytes. |
| `X-IntelliTriage-Timestamp` | Required w/ Sig | Unix epoch seconds (or RFC3339/ISO timestamp); rejected if missing/invalid or if skew exceeds `WEBHOOK_HMAC_MAX_SKEW_SECONDS` (default `300s`). |
| `Idempotency-Key` | Optional | Enables exact HTTP response replay (`200 OK`, `idempotent_replay: true`) on client retries. |
| `X-Alert-Source` | Optional | Explicit source tag (`prometheus`, `grafana`, `datadog`, `custom`, matching `^[a-z0-9][a-z0-9_-]{1,63}$`). |

---

## Sample Payloads

### 1. Prometheus Alertmanager v4 Payload
```json
{
  "version": "4",
  "status": "firing",
  "receiver": "intellitriage-webhook",
  "commonLabels": {
    "env": "prod",
    "cluster": "us-east-1",
    "service": "checkout-api"
  },
  "alerts": [
    {
      "status": "firing",
      "labels": {
        "alertname": "Checkout5xxSpike",
        "severity": "critical",
        "instance": "pod-checkout-7f9a"
      },
      "annotations": {
        "summary": "Checkout API HTTP 5xx rate exceeded 5%",
        "runbook_url": "https://runbooks.internal/checkout-5xx"
      },
      "startsAt": "2026-12-10T14:00:00Z"
    }
  ]
}
```

### 2. Generic JSON Alert Payload
```json
{
  "alert_name": "DatabaseConnectionPoolExhausted",
  "status": "firing",
  "severity": "critical",
  "source": "custom-monitor",
  "service": "postgres-primary",
  "env": "prod",
  "cluster": "us-east-1",
  "summary": "Active PostgreSQL connections reached 98%",
  "starts_at": "2026-12-10T14:00:00Z"
}
```

---

## Example Successful Response (`201 Created`)

```json
{
  "success": true,
  "received": 1,
  "accepted_count": 1,
  "persisted_count": 1,
  "ingestion_id": "38b5d4e2-90a2-415d-b772-9c3af2ec4b11",
  "received_at": "2026-12-11T03:30:00Z",
  "source": "prometheus",
  "idempotent_replay": false,
  "created_incidents": 1,
  "attached_alerts": 0,
  "deduplicated_alerts": 0,
  "resolved_alerts": 0,
  "suppressed_alerts": 0,
  "noop_alerts": 0,
  "outcomes": [
    {
      "alert_id": "7f6b1a93-3b54-4a2b-8f2a-a2a0b48d1d44",
      "incident_id": "e41bc20c-8d97-41c7-8d6a-0c8e7fb5a39c",
      "dedup_key": "prometheus:6c8f3854...",
      "correlation_key": "default:prod:us-east-1:svc=checkout-api",
      "source": "prometheus",
      "outcome": "created"
    }
  ],
  "details": {}
}
```

## HTTP Status Codes & Error Formats

| Status | Meaning |
| :--- | :--- |
| `201 Created` | New alert(s) persisted in PostgreSQL. |
| `200 OK` | Idempotent replay (`Idempotency-Key`), deduplicated repeat firing, resolved, or suppressed alert. |
| `400 Bad Request` | Malformed or empty JSON body (`code: "invalid_json"`). |
| `401 Unauthorized` | Missing/invalid API key, revoked key, or invalid HMAC signature. |
| `403 Forbidden` | Source IP outside `WEBHOOK_ALLOWED_CIDRS`. |
| `409 Conflict` | `Idempotency-Key` reused with a different payload hash. |
| `413 Content Too Large` | Body exceeds `WEBHOOK_MAX_BODY_BYTES` (default 2 MB). |
| `422 Unprocessable Entity` | Missing required fields, invalid severity/status, or invalid timestamp ordering (`ends_at < starts_at`). |
| `429 Too Many Requests` | Sliding-window per-key rate limit exceeded. |
| `503 Service Unavailable` | Transient database retries exhausted (`code: "database_unavailable"`). |

### Example Error Payloads

**401 Unauthorized (Missing / Invalid API Key):**
```json
{
  "code": "unauthorized",
  "message": "Invalid, expired, or unscoped API key",
  "details": null,
  "request_id": "9f21a1e0-..."
}
```

**400 Bad Request (Malformed JSON):**
```json
{
  "code": "invalid_json",
  "message": "Malformed JSON payload",
  "details": { "line": 1, "column": 3 },
  "request_id": "9f21a1e0-..."
}
```

**422 Unprocessable Entity (Schema Validation):**
```json
{
  "code": "validation_error",
  "message": "Alert payload validation failed",
  "details": [{ "loc": ["alert_name"], "msg": "Field required", "type": "missing" }],
  "request_id": "9f21a1e0-..."
}
```

---

## Local Testing & Alertmanager Setup

### 1. Provision a Webhook API Key & Test Locally
1. Seed your local PostgreSQL database to generate an initial webhook API key (`itk_live_...`, shown once in stdout):
   ```powershell
   cd C:\Users\vinay\.gemini\antigravity\scratch\intellitriage\backend
   .\.venv\Scripts\python.exe -m app.cli seed
   ```
   *(Or sign in as Admin on `/login`, navigate to **API Integrations -> API Keys**, and create an `ingest:alerts` key.)*
2. Open the interactive **Webhook Ingestion Test Simulator** at **`http://localhost:5173/foundation`**, paste your Bearer API key, choose a preset (`Valid Prometheus v4`, `Valid Generic JSON`, `Invalid JSON`, or `Missing Fields`), and click **`POST /api/v1/alerts/webhook`**.
3. Or test directly from PowerShell:
   ```powershell
   $headers = @{
     "Authorization" = "Bearer <YOUR_API_KEY>"
     "Content-Type"  = "application/json"
     "X-Alert-Source" = "prometheus"
   }
   Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/alerts/webhook" `
     -Headers $headers -Body (Get-Content ..\infra\scripts\sample_alertmanager_payload.json -Raw)
   ```

### 2. Configure Prometheus Alertmanager (`alertmanager.yml`)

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
      - url: "http://backend:8000/api/v1/alerts/webhook"
        send_resolved: true
        http_config:
          authorization:
            type: Bearer
            credentials: "<INTELLITRIAGE_API_KEY>"
```
*(In local dev outside Docker, replace `backend:8000` with `host.docker.internal:8000` or `127.0.0.1:8000`; never commit real credentials.)*

---

## Alert Retrieval APIs

- `GET /api/v1/alerts` — List alerts (`status`, `severity`, `source`, `alert_name`, `incident_id`, `label=key:value`, `limit`, `offset`).
- `GET /api/v1/alerts/{alert_id}` — Retrieve full normalized alert and labels.
- `GET /api/v1/alerts/{alert_id}/events` — Retrieve immutable deduplication/lifecycle event audit log.
