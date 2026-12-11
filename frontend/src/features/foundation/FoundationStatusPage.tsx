import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  CheckCircle2,
  Database,
  RefreshCw,
  Send,
  Server,
  ShieldAlert,
  Webhook,
} from "lucide-react";

import { useAuthStore } from "../../stores/authStore";

interface HealthReadyPayload {
  status: string;
  database?: string;
  event_bus?: string;
}

interface DbRoundtripPayload {
  status: string;
  database: string;
  record_id?: string;
  probe_key?: string;
  checked_at?: string;
  total_records?: number;
  message: string;
}

const PRESET_PAYLOADS: Record<string, { label: string; body: string; source: string }> = {
  prometheus: {
    label: "Valid Prometheus v4",
    source: "prometheus",
    body: JSON.stringify(
      {
        version: "4",
        status: "firing",
        receiver: "intellitriage-webhook",
        commonLabels: { env: "prod", cluster: "us-east-1", service: "checkout-api" },
        alerts: [
          {
            status: "firing",
            labels: {
              alertname: "Checkout5xxSpike",
              severity: "critical",
              instance: "pod-checkout-7f9a",
            },
            annotations: {
              summary: "Checkout API HTTP 5xx rate > 5%",
              runbook_url: "https://runbooks.internal/checkout-5xx",
            },
            startsAt: new Date().toISOString(),
          },
        ],
      },
      null,
      2,
    ),
  },
  generic: {
    label: "Valid Generic JSON",
    source: "custom-monitor",
    body: JSON.stringify(
      {
        alert_name: "PostgresConnectionSaturation",
        status: "firing",
        severity: "high",
        source: "custom-monitor",
        service: "postgres-primary",
        env: "prod",
        summary: "Active DB connections exceeded 90%",
        starts_at: new Date().toISOString(),
      },
      null,
      2,
    ),
  },
  invalid_json: {
    label: "Invalid JSON (400)",
    source: "custom",
    body: "{ malformed json payload",
  },
  missing_fields: {
    label: "Missing Fields (422)",
    source: "prometheus",
    body: JSON.stringify(
      {
        version: "4",
        alerts: [{ status: "firing", labels: { env: "prod" } }],
      },
      null,
      2,
    ),
  },
};

export function FoundationStatusPage() {
  const [backendConnected, setBackendConnected] = useState<boolean | null>(null);
  const [databaseStatus, setDatabaseStatus] = useState<string>("checking");
  const [appHealth, setAppHealth] = useState<string>("checking");
  const [eventBusStatus, setEventBusStatus] = useState<string>("checking");
  const [lastChecked, setLastChecked] = useState<string | null>(null);
  const [isRefreshing, setIsRefreshing] = useState(false);

  const [dbTestResult, setDbTestResult] = useState<DbRoundtripPayload | null>(null);
  const [isTestingDb, setIsTestingDb] = useState(false);

  // Webhook simulator state targeting POST /api/v1/alerts/webhook
  const [apiKey, setApiKey] = useState("");
  const [alertSource, setAlertSource] = useState("prometheus");
  const [idempotencyKey, setIdempotencyKey] = useState("");
  const [webhookBody, setWebhookBody] = useState(PRESET_PAYLOADS.prometheus.body);
  const [webhookResult, setWebhookResult] = useState<{ status: number; body: string } | null>(null);
  const [isSendingWebhook, setIsSendingWebhook] = useState(false);

  const accessToken = useAuthStore((s) => s.accessToken);

  const checkHealth = useCallback(async () => {
    setIsRefreshing(true);
    try {
      const liveRes = await fetch("/health/live");
      setBackendConnected(liveRes.ok);

      const readyRes = await fetch("/health/ready");
      const readyData = (await readyRes.json()) as HealthReadyPayload;
      setDatabaseStatus(readyData.database || (readyRes.ok ? "ok" : "unavailable"));
      setAppHealth(readyData.status || (readyRes.ok ? "ok" : "degraded"));
      setEventBusStatus(readyData.event_bus || "unknown");
    } catch {
      setBackendConnected(false);
      setDatabaseStatus("unavailable");
      setAppHealth("unreachable");
      setEventBusStatus("disconnected");
    } finally {
      setLastChecked(new Date().toLocaleTimeString());
      setIsRefreshing(false);
    }
  }, []);

  // Triggers a real PostgreSQL INSERT + SELECT probe via POST /health/db-test
  const runDatabaseRoundtrip = async () => {
    setIsTestingDb(true);
    try {
      const headers: Record<string, string> = {};
      if (accessToken) {
        headers["Authorization"] = `Bearer ${accessToken}`;
      }
      const res = await fetch("/health/db-test", { method: "POST", headers });
      const data = (await res.json()) as Partial<DbRoundtripPayload> & { message?: string };
      if (!res.ok && data.status !== "error") {
        setDbTestResult({
          status: "error",
          database: res.status === 503 ? "unavailable" : "auth_required",
          message:
            data.message ||
            (res.status === 401 || res.status === 403
              ? "Admin sign-in is required on /login before running the DB write probe."
              : `Database probe failed (HTTP ${res.status})`),
        });
      } else {
        setDbTestResult({
          status: data.status || "ok",
          database: data.database || "connected",
          record_id: data.record_id,
          probe_key: data.probe_key,
          checked_at: data.checked_at,
          total_records: data.total_records,
          message: data.message || "PostgreSQL write and read verified",
        });
      }
      await checkHealth();
    } catch {
      setDbTestResult({
        status: "error",
        database: "unavailable",
        message: "Unable to reach FastAPI /health/db-test endpoint",
      });
    } finally {
      setIsTestingDb(false);
    }
  };

  const sendWebhookRequest = async () => {
    setIsSendingWebhook(true);
    try {
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
      };
      if (apiKey.trim()) {
        headers["Authorization"] = `Bearer ${apiKey.trim()}`;
      }
      if (alertSource.trim()) {
        headers["X-Alert-Source"] = alertSource.trim();
      }
      if (idempotencyKey.trim()) {
        headers["Idempotency-Key"] = idempotencyKey.trim();
      }

      const res = await fetch("/api/v1/alerts/webhook", {
        method: "POST",
        headers,
        body: webhookBody,
      });
      const text = await res.text();
      let formatted = text;
      try {
        formatted = JSON.stringify(JSON.parse(text), null, 2);
      } catch {
        // Keep raw text
      }
      setWebhookResult({ status: res.status, body: formatted });
    } catch (err) {
      setWebhookResult({
        status: 0,
        body: err instanceof Error ? err.message : "Network error sending webhook",
      });
    } finally {
      setIsSendingWebhook(false);
    }
  };

  useEffect(() => {
    void checkHealth();
  }, [checkHealth]);

  const backendOk = backendConnected === true;
  const dbOk = databaseStatus === "ok";
  const healthOk = appHealth === "ok";

  return (
    <div className="min-h-screen bg-slate-950 px-4 py-10 text-slate-100">
      <div className="mx-auto max-w-4xl space-y-6">
        {/* Project Header */}
        <header className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-slate-800 bg-slate-900/80 p-6">
          <div className="flex items-center gap-3.5">
            <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-cyan-500/15 ring-1 ring-cyan-500/30">
              <Activity className="h-6 w-6 text-cyan-400" />
            </div>
            <div>
              <h1 className="text-2xl font-bold tracking-tight text-white">IntelliTriage</h1>
              <p className="text-xs text-slate-400">
                Foundation Health &amp; Webhook Alert Ingestion Verification
              </p>
            </div>
          </div>

          <button
            onClick={() => void checkHealth()}
            disabled={isRefreshing}
            className="inline-flex min-h-[40px] items-center gap-2 rounded-lg border border-slate-700 bg-slate-950 px-3.5 py-2 text-xs font-medium text-slate-200 hover:border-slate-600 hover:bg-slate-800 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isRefreshing ? "animate-spin" : ""}`} />
            Refresh Status
          </button>
        </header>

        {/* Status Grid */}
        <section className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>Backend Connection</span>
              <Server className="h-4 w-4 text-cyan-400" />
            </div>
            <div className="mt-3 flex items-center gap-2">
              {backendOk ? (
                <CheckCircle2 className="h-5 w-5 text-emerald-400" />
              ) : (
                <ShieldAlert className="h-5 w-5 text-rose-400" />
              )}
              <span
                className={`text-base font-semibold ${
                  backendOk ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {backendConnected === null
                  ? "Checking..."
                  : backendOk
                    ? "Connected (FastAPI)"
                    : "Disconnected"}
              </span>
            </div>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>Database Connection</span>
              <Database className="h-4 w-4 text-cyan-400" />
            </div>
            <div className="mt-3 flex items-center gap-2">
              {dbOk ? (
                <CheckCircle2 className="h-5 w-5 text-emerald-400" />
              ) : (
                <ShieldAlert className="h-5 w-5 text-amber-400" />
              )}
              <span
                className={`text-base font-semibold capitalize ${
                  dbOk ? "text-emerald-300" : "text-amber-300"
                }`}
              >
                {dbOk ? "Connected (PostgreSQL)" : databaseStatus}
              </span>
            </div>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>Application Health</span>
              <Activity className="h-4 w-4 text-cyan-400" />
            </div>
            <div className="mt-3 flex items-center gap-2">
              {healthOk ? (
                <CheckCircle2 className="h-5 w-5 text-emerald-400" />
              ) : (
                <ShieldAlert className="h-5 w-5 text-rose-400" />
              )}
              <span
                className={`text-base font-semibold uppercase ${
                  healthOk ? "text-emerald-300" : "text-rose-300"
                }`}
              >
                {appHealth}
              </span>
            </div>
            <div className="mt-1 text-[11px] text-slate-500">Event bus: {eventBusStatus}</div>
          </div>
        </section>

        {/* PostgreSQL Save & Retrieve Verification */}
        <section className="space-y-4 rounded-2xl border border-slate-800 bg-slate-900/60 p-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold text-white">
                PostgreSQL Persistence Round-Trip Test
              </h2>
              <p className="text-xs text-slate-400">
                Inserts a test record into <code className="text-cyan-300">foundation_checks</code>{" "}
                and queries it back via SQLAlchemy async.
              </p>
            </div>
            <button
              onClick={() => void runDatabaseRoundtrip()}
              disabled={isTestingDb}
              className="inline-flex min-h-[40px] items-center gap-2 rounded-lg bg-cyan-600 px-4 py-2 text-xs font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
            >
              <Database className="h-4 w-4" />
              {isTestingDb ? "Testing DB..." : "Test Save & Retrieve"}
            </button>
          </div>

          {dbTestResult ? (
            <div
              className={`rounded-xl border p-4 text-xs ${
                dbTestResult.status === "ok"
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
                  : "border-rose-500/40 bg-rose-500/10 text-rose-200"
              }`}
            >
              <div className="font-semibold">{dbTestResult.message}</div>
              {dbTestResult.record_id ? (
                <div className="mt-2 space-y-1 font-mono text-[11px]">
                  <div>record_id: {dbTestResult.record_id}</div>
                  <div>probe_key: {dbTestResult.probe_key}</div>
                  <div>checked_at: {dbTestResult.checked_at}</div>
                  <div>total_records: {dbTestResult.total_records}</div>
                </div>
              ) : null}
            </div>
          ) : null}

          <div className="text-[11px] text-slate-500">
            Last checked: {lastChecked || "pending"}
          </div>
        </section>

        {/* Webhook Ingestion Simulator */}
        <section className="space-y-4 rounded-2xl border border-slate-800 bg-slate-900/60 p-6 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Webhook className="h-4 w-4 text-cyan-400" />
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-sm font-semibold text-white">
                    Webhook Ingestion Test Simulator
                  </h2>
                  <span className="rounded bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber-200">
                    Legacy Foundation Probe
                  </span>
                </div>
                <p className="text-slate-400">
                  Sends live HTTP POST requests to{" "}
                  <code className="text-cyan-300">/api/v1/alerts/webhook</code>. For batch scenarios
                  and real-time incident tracking, use the{" "}
                  <a href="/simulator" className="text-cyan-300 underline hover:text-cyan-200">
                    Alert Simulator
                  </a>
                  .
                </p>
              </div>
            </div>

            <div className="flex flex-wrap gap-1.5">
              {Object.entries(PRESET_PAYLOADS).map(([key, preset]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => {
                    setWebhookBody(preset.body);
                    setAlertSource(preset.source);
                  }}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-[11px] font-medium text-slate-300 hover:border-cyan-500/40 hover:text-white"
                >
                  {preset.label}
                </button>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div>
              <label className="mb-1 block text-slate-400">Bearer API Key (from CLI seed)</label>
              <input
                type="password"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                placeholder="itk_live_..."
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">X-Alert-Source</label>
              <input
                value={alertSource}
                onChange={(e) => setAlertSource(e.target.value)}
                placeholder="prometheus"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">Idempotency-Key (optional)</label>
              <input
                value={idempotencyKey}
                onChange={(e) => setIdempotencyKey(e.target.value)}
                placeholder="req-001"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
              />
            </div>
          </div>

          <div>
            <label className="mb-1 block text-slate-400">Raw JSON Payload</label>
            <textarea
              rows={9}
              value={webhookBody}
              onChange={(e) => setWebhookBody(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 font-mono text-[11px] text-slate-200 focus:border-cyan-500 focus:outline-none"
            />
          </div>

          <div className="flex justify-end">
            <button
              type="button"
              onClick={() => void sendWebhookRequest()}
              disabled={isSendingWebhook}
              className="inline-flex min-h-[40px] items-center gap-2 rounded-lg bg-cyan-600 px-4 py-2 font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
            >
              <Send className="h-3.5 w-3.5" />
              {isSendingWebhook ? "Sending..." : "POST /api/v1/alerts/webhook"}
            </button>
          </div>

          {webhookResult ? (
            <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-950 p-3.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold text-slate-300">HTTP Response</span>
                <span
                  className={`rounded px-2 py-0.5 font-mono font-semibold ${
                    webhookResult.status >= 200 && webhookResult.status < 300
                      ? "bg-emerald-500/20 text-emerald-300"
                      : "bg-rose-500/20 text-rose-300"
                  }`}
                >
                  Status {webhookResult.status}
                </span>
              </div>

              {(() => {
                let parsed: Record<string, unknown> | null = null;
                try {
                  const candidate = JSON.parse(webhookResult.body) as unknown;
                  if (candidate && typeof candidate === "object") {
                    parsed = candidate as Record<string, unknown>;
                  }
                } catch {
                  parsed = null;
                }
                if (!parsed) return null;

                if (webhookResult.status >= 200 && webhookResult.status < 300) {
                  const accepted =
                    typeof parsed.accepted_count === "number"
                      ? parsed.accepted_count
                      : typeof parsed.received === "number"
                        ? parsed.received
                        : 0;
                  const persisted =
                    typeof parsed.persisted_count === "number"
                      ? parsed.persisted_count
                      : Number(parsed.created_incidents ?? 0) +
                        Number(parsed.attached_alerts ?? 0) +
                        Number(parsed.deduplicated_alerts ?? 0) +
                        Number(parsed.resolved_alerts ?? 0) +
                        Number(parsed.suppressed_alerts ?? 0);
                  const ingestionId =
                    typeof parsed.ingestion_id === "string" ? parsed.ingestion_id : "—";
                  const createdIncidents = Number(parsed.created_incidents ?? 0);
                  const attachedAlerts = Number(parsed.attached_alerts ?? 0);
                  const deduplicatedAlerts = Number(parsed.deduplicated_alerts ?? 0);
                  const outcomes = Array.isArray(parsed.outcomes)
                    ? (parsed.outcomes as Array<Record<string, unknown>>)
                    : [];

                  return (
                    <div className="space-y-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-2.5 text-[11px] text-emerald-100">
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                        <div>
                          <span className="text-emerald-300/80">Accepted Alerts:</span>{" "}
                          <strong className="font-mono text-white">{accepted}</strong>
                        </div>
                        <div>
                          <span className="text-emerald-300/80">Persisted Alerts:</span>{" "}
                          <strong className="font-mono text-white">{persisted}</strong>
                        </div>
                        <div className="truncate font-mono" title={ingestionId}>
                          <span className="font-sans text-emerald-300/80">Ingestion ID:</span>{" "}
                          {ingestionId}
                        </div>
                      </div>
                      <div className="grid grid-cols-1 gap-2 border-t border-emerald-500/20 pt-2 sm:grid-cols-3">
                        <div>
                          <span className="text-emerald-300/80">Created Incidents:</span>{" "}
                          <strong className="font-mono text-white">{createdIncidents}</strong>
                        </div>
                        <div>
                          <span className="text-emerald-300/80">Attached to Incident:</span>{" "}
                          <strong className="font-mono text-white">{attachedAlerts}</strong>
                        </div>
                        <div>
                          <span className="text-emerald-300/80">Deduplicated:</span>{" "}
                          <strong className="font-mono text-white">{deduplicatedAlerts}</strong>
                        </div>
                      </div>
                      {outcomes.length > 0 ? (
                        <div className="flex flex-wrap gap-1.5 border-t border-emerald-500/20 pt-2">
                          {outcomes.slice(0, 4).map((out, idx) => (
                            <span
                              key={idx}
                              className="rounded bg-slate-950/70 px-2 py-0.5 font-mono text-[10px] text-emerald-200 ring-1 ring-emerald-500/30"
                            >
                              {String(out.outcome ?? "processed")}
                              {out.correlation_key ? ` · ${String(out.correlation_key)}` : ""}
                            </span>
                          ))}
                        </div>
                      ) : null}
                    </div>
                  );
                }

                const errorCategory =
                  webhookResult.status === 401 || webhookResult.status === 403
                    ? "Authentication Error"
                    : webhookResult.status === 400
                      ? "Malformed JSON Error"
                      : webhookResult.status === 422
                        ? "Payload Validation Error"
                        : "Server / Database Error";
                const errorMsg =
                  typeof parsed.message === "string"
                    ? parsed.message
                    : typeof parsed.detail === "string"
                      ? parsed.detail
                      : "Webhook request rejected";

                return (
                  <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-2.5 text-[11px] text-rose-200">
                    <div className="font-semibold text-rose-100">{errorCategory}</div>
                    <div className="mt-0.5">{errorMsg}</div>
                  </div>
                );
              })()}

              <pre className="max-h-60 overflow-auto font-mono text-[11px] text-slate-300">
                {webhookResult.body}
              </pre>
            </div>
          ) : null}
        </section>
      </div>
    </div>
  );
}
