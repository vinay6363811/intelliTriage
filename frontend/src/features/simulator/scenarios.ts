export type SimulatorScenarioId =
  | "single_alert"
  | "duplicate_alerts"
  | "related_alerts"
  | "critical_incident"
  | "low_severity"
  | "payment_outage"
  | "database_failure"
  | "cpu_spike"
  | "memory_spike"
  | "api_latency_spike"
  | "scale_100"
  | "scale_1000";

export interface SimulatorAlertItem {
  status: "firing" | "resolved";
  labels: Record<string, string>;
  annotations: Record<string, string>;
  startsAt: string;
  endsAt?: string;
}

export interface SimulatorScenario {
  id: SimulatorScenarioId;
  label: string;
  category: "core" | "outage" | "resource" | "scale";
  description: string;
  defaultCount: number;
  defaultBatchSize: number;
  defaultRatePerSec: number; // 0 = unthrottled burst
  buildAlert: (index: number, runTag: string, timestampIso: string) => SimulatorAlertItem;
}

const SERVICE_POOL = [
  "checkout-api",
  "payment-gateway",
  "postgres-primary",
  "api-gateway",
  "order-processor",
];

const SCALE_TEMPLATES: Array<{
  alertname: string;
  severity: string;
  service: string;
  summary: string;
}> = [
  {
    alertname: "Checkout5xxErrorSpike",
    severity: "critical",
    service: "checkout-api",
    summary: "HTTP 5xx error ratio above 5% threshold",
  },
  {
    alertname: "PaymentGatewayTimeout",
    severity: "critical",
    service: "payment-gateway",
    summary: "Payment authorization upstream latency exceeded 4s",
  },
  {
    alertname: "PostgresConnectionSaturation",
    severity: "high",
    service: "postgres-primary",
    summary: "Active PostgreSQL connections above 90% pool capacity",
  },
  {
    alertname: "APILatencyP99Spike",
    severity: "high",
    service: "api-gateway",
    summary: "Edge API p99 response latency > 1800ms",
  },
  {
    alertname: "WorkerCPUUtilizationHigh",
    severity: "warning",
    service: "order-processor",
    summary: "Worker CPU saturation > 88%",
  },
];

function makeAlert(
  alertname: string,
  severity: "critical" | "high" | "warning" | "info",
  service: string,
  instance: string,
  summary: string,
  timestampIso: string,
  extraLabels: Record<string, string> = {},
): SimulatorAlertItem {
  return {
    status: "firing",
    labels: {
      alertname,
      severity,
      service,
      env: "prod",
      cluster: "us-east-1",
      instance,
      ...extraLabels,
    },
    annotations: {
      summary,
      description: `Simulated Alertmanager webhook alert (${alertname}) for ${service} on ${instance}.`,
      runbook_url: `https://runbooks.internal/${service}/${alertname.toLowerCase()}`,
    },
    startsAt: timestampIso,
  };
}

export const SIMULATOR_SCENARIOS: SimulatorScenario[] = [
  {
    id: "single_alert",
    label: "Single Alert",
    category: "core",
    description: "Sends 1 standalone warning alert to verify baseline ingestion.",
    defaultCount: 1,
    defaultBatchSize: 1,
    defaultRatePerSec: 10,
    buildAlert: (_i, runTag, ts) =>
      makeAlert(
        `SingleHealthCheckWarning_${runTag}`,
        "warning",
        "checkout-api",
        `pod-checkout-${runTag}-01`,
        "Elevated checkout response jitter observed",
        ts,
      ),
  },
  {
    id: "duplicate_alerts",
    label: "Duplicate Alerts (10x)",
    category: "core",
    description: "Fires 10 identical alerts on the same instance to trigger deduplication.",
    defaultCount: 10,
    defaultBatchSize: 1,
    defaultRatePerSec: 20,
    buildAlert: (_i, runTag, ts) =>
      makeAlert(
        `Duplicate5xxBurst_${runTag}`,
        "high",
        "checkout-api",
        `pod-checkout-dup-${runTag}`,
        "Repeated 502 Bad Gateway burst on single pod",
        ts,
      ),
  },
  {
    id: "related_alerts",
    label: "Related Alerts (Correlated)",
    category: "core",
    description: "Sends CPU, Memory, and API latency alerts across correlated services.",
    defaultCount: 3,
    defaultBatchSize: 1,
    defaultRatePerSec: 10,
    buildAlert: (i, runTag, ts) => {
      const triad = [
        makeAlert(
          "CheckoutCPUExhaustion",
          "high",
          "checkout-api",
          `node-prod-a-${runTag}`,
          "CPU saturation 96% on checkout node",
          ts,
          { host: `ip-10-0-1-10-${runTag}` },
        ),
        makeAlert(
          "CheckoutMemoryPressure",
          "high",
          "checkout-api",
          `node-prod-a-${runTag}`,
          "JVM heap usage exceeded 92% on checkout node",
          ts,
          { host: `ip-10-0-1-10-${runTag}` },
        ),
        makeAlert(
          "CheckoutAPILatencySpike",
          "critical",
          "checkout-api",
          `node-prod-a-${runTag}`,
          "Checkout API p99 latency > 2400ms",
          ts,
          { host: `ip-10-0-1-10-${runTag}` },
        ),
      ];
      return triad[i % triad.length];
    },
  },
  {
    id: "critical_incident",
    label: "Critical Incident (P1)",
    category: "core",
    description: "Triggers a severity=critical P1 incident requiring immediate triage.",
    defaultCount: 1,
    defaultBatchSize: 1,
    defaultRatePerSec: 10,
    buildAlert: (_i, runTag, ts) =>
      makeAlert(
        `CriticalCoreAPIDown_${runTag}`,
        "critical",
        "api-gateway",
        `edge-gw-${runTag}-01`,
        "Critical P1 edge gateway availability < 50%",
        ts,
      ),
  },
  {
    id: "low_severity",
    label: "Low-Severity Alert (P4)",
    category: "core",
    description: "Triggers an informational P4 alert to test noise isolation.",
    defaultCount: 1,
    defaultBatchSize: 1,
    defaultRatePerSec: 10,
    buildAlert: (_i, runTag, ts) =>
      makeAlert(
        `LowSeverityCertNotice_${runTag}`,
        "info",
        "api-gateway",
        `edge-cert-${runTag}`,
        "Non-urgent TLS certificate rotation reminder in 21 days",
        ts,
      ),
  },
  {
    id: "payment_outage",
    label: "Payment Service Outage",
    category: "outage",
    description: "Multi-symptom P1 outage across payment-gateway and checkout-api.",
    defaultCount: 6,
    defaultBatchSize: 1,
    defaultRatePerSec: 12,
    buildAlert: (i, runTag, ts) => {
      const variants = [
        makeAlert(
          `PaymentGatewayTotalOutage_${runTag}`,
          "critical",
          "payment-gateway",
          `pay-gw-${runTag}-1`,
          "Payment gateway upstream returning 503 Service Unavailable",
          ts,
        ),
        makeAlert(
          `PaymentAuthorizationTimeouts_${runTag}`,
          "critical",
          "payment-gateway",
          `pay-gw-${runTag}-2`,
          "Card settlement timeouts exceeded 40%",
          ts,
        ),
        makeAlert(
          `PaymentWebhookBacklog_${runTag}`,
          "high",
          "payment-gateway",
          `pay-worker-${runTag}-1`,
          "Unprocessed payment webhooks > 15,000",
          ts,
        ),
      ];
      return variants[i % variants.length];
    },
  },
  {
    id: "database_failure",
    label: "Database Failure",
    category: "outage",
    description: "Simulates primary PostgreSQL saturation, replication lag, and query failures.",
    defaultCount: 6,
    defaultBatchSize: 1,
    defaultRatePerSec: 12,
    buildAlert: (i, runTag, ts) => {
      const variants = [
        makeAlert(
          `PostgresPrimaryUnreachable_${runTag}`,
          "critical",
          "postgres-primary",
          `pg-main-${runTag}`,
          "PostgreSQL primary health probe failing",
          ts,
        ),
        makeAlert(
          `PostgresPoolExhausted_${runTag}`,
          "critical",
          "postgres-primary",
          `pg-bouncer-${runTag}`,
          "PgBouncer waiting client queue saturated",
          ts,
        ),
        makeAlert(
          `PostgresReplicationLagCritical_${runTag}`,
          "high",
          "postgres-primary",
          `pg-replica-${runTag}`,
          "WAL replication lag > 45 seconds",
          ts,
        ),
      ];
      return variants[i % variants.length];
    },
  },
  {
    id: "cpu_spike",
    label: "CPU Spike",
    category: "resource",
    description: "Injects high CPU saturation alerts across worker compute nodes.",
    defaultCount: 5,
    defaultBatchSize: 1,
    defaultRatePerSec: 15,
    buildAlert: (i, runTag, ts) =>
      makeAlert(
        `HostCPUUtilizationSpike_${runTag}`,
        i === 0 ? "critical" : "high",
        "order-processor",
        `worker-cpu-${runTag}-${(i % 2) + 1}`,
        "Sustained CPU usage at 97.4% over 5m window",
        ts,
      ),
  },
  {
    id: "memory_spike",
    label: "Memory Spike",
    category: "resource",
    description: "Injects memory saturation & OOM-kill risk alerts across service pods.",
    defaultCount: 5,
    defaultBatchSize: 1,
    defaultRatePerSec: 15,
    buildAlert: (i, runTag, ts) =>
      makeAlert(
        `ContainerMemorySpike_${runTag}`,
        i === 0 ? "critical" : "high",
        "order-processor",
        `worker-mem-${runTag}-${(i % 2) + 1}`,
        "Container RSS memory > 94% limit (OOM imminent)",
        ts,
      ),
  },
  {
    id: "api_latency_spike",
    label: "API Latency Spike",
    category: "resource",
    description: "Simulates severe tail-latency regression across public API routes.",
    defaultCount: 5,
    defaultBatchSize: 1,
    defaultRatePerSec: 15,
    buildAlert: (i, runTag, ts) =>
      makeAlert(
        `GatewayAPILatencyP99Spike_${runTag}`,
        i < 2 ? "critical" : "high",
        "api-gateway",
        `api-edge-${runTag}-${(i % 2) + 1}`,
        "p99 API latency jumped from 140ms to 3200ms",
        ts,
      ),
  },
  {
    id: "scale_100",
    label: "100 Alerts Stress Test",
    category: "scale",
    description:
      "Sends 100 real webhook alerts with realistic duplicate keys and service fan-out.",
    defaultCount: 100,
    defaultBatchSize: 10,
    defaultRatePerSec: 50,
    buildAlert: (i, runTag, ts) => {
      const tpl = SCALE_TEMPLATES[i % SCALE_TEMPLATES.length];
      // Cycle across 12 distinct instances so ~85 alerts become tracked duplicates & ~15 unique
      const instanceIdx = i % 3;
      const service = SERVICE_POOL[i % SERVICE_POOL.length];
      return makeAlert(
        `${tpl.alertname}_${runTag}`,
        tpl.severity as "critical" | "high" | "warning" | "info",
        service,
        `pod-${service}-${instanceIdx}`,
        `${tpl.summary} (batch event #${i + 1})`,
        ts,
      );
    },
  },
  {
    id: "scale_1000",
    label: "1,000 Alerts Load Test",
    category: "scale",
    description:
      "Stress-tests webhook ingestion, deduplication, and correlation with 1,000 alerts.",
    defaultCount: 1000,
    defaultBatchSize: 25,
    defaultRatePerSec: 200,
    buildAlert: (i, runTag, ts) => {
      const tpl = SCALE_TEMPLATES[i % SCALE_TEMPLATES.length];
      const instanceIdx = i % 4;
      const service = SERVICE_POOL[i % SERVICE_POOL.length];
      return makeAlert(
        `${tpl.alertname}_${runTag}`,
        tpl.severity as "critical" | "high" | "warning" | "info",
        service,
        `pod-${service}-${instanceIdx}`,
        `${tpl.summary} (load event #${i + 1})`,
        ts,
      );
    },
  },
];

export function buildPrometheusWebhookBody(
  alerts: SimulatorAlertItem[],
  webhookStatus?: "firing" | "resolved",
) {
  const first = alerts[0];
  const resolvedStatus = webhookStatus ?? first?.status ?? "firing";
  return {
    version: "4",
    status: resolvedStatus,
    receiver: "intellitriage-webhook",
    groupLabels: {
      service: first?.labels.service ?? "checkout-api",
      env: first?.labels.env ?? "prod",
    },
    commonLabels: {
      env: first?.labels.env ?? "prod",
      cluster: first?.labels.cluster ?? "us-east-1",
    },
    alerts,
  };
}
