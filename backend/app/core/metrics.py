"""Prometheus self-instrumentation metrics for IntelliTriage."""

from prometheus_client import Counter, Gauge, Histogram

WEBHOOK_REQUESTS_TOTAL = Counter(
    "intellitriage_webhooks_total",
    "Total incoming Alertmanager webhook requests",
    ["status"],
)

WEBHOOK_DURATION_SECONDS = Histogram(
    "intellitriage_webhook_duration_seconds",
    "Time spent processing Alertmanager webhook batches",
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)

ALERT_OUTCOMES_TOTAL = Counter(
    "intellitriage_alert_outcomes_total",
    "Alert processing outcomes after deduplication and correlation",
    ["outcome"],
)

WS_ACTIVE_CONNECTIONS = Gauge(
    "intellitriage_ws_active_connections",
    "Currently connected real-time WebSocket triage clients",
)

WEBPUSH_DELIVERIES_TOTAL = Counter(
    "intellitriage_webpush_deliveries_total",
    "Web Push delivery outcomes",
    ["status"],
)
