import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Cpu,
  Database,
  ExternalLink,
  Flame,
  FlaskConical,
  Gauge,
  KeyRound,
  Layers,
  Play,
  Send,
  SlidersHorizontal,
  Square,
  Webhook,
  Zap,
} from "lucide-react";

import { createApiKey } from "../../api/auth";
import { API_BASE_URL } from "../../api/client";
import { isOrgAdminUser, useAuthStore } from "../../stores/authStore";
import { useUIStore } from "../../stores/uiStore";
import type { IngestSummaryResponse } from "../../types/api";
import {
  SIMULATOR_SCENARIOS,
  type SimulatorScenario,
  type SimulatorScenarioId,
  buildPrometheusWebhookBody,
} from "./scenarios";

const RAW_PRESETS: Record<string, { label: string; source: string; body: string }> = {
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
    body: "{ malformed json",
  },
  missing_fields: {
    label: "Missing Fields (422)",
    source: "prometheus",
    body: JSON.stringify(
      { version: "4", alerts: [{ status: "firing", labels: { env: "prod" } }] },
      null,
      2,
    ),
  },
};

interface RunStats {
  alertsSent: number;
  targetAlerts: number;
  successfulRequests: number;
  failedRequests: number;
  duplicateAlerts: number;
  correlatedAlerts: number;
  resolvedAlerts: number;
  incidentsCreated: number;
  durationMs: number;
}

interface RequestLogEntry {
  requestIndex: number;
  status: number;
  ok: boolean;
  batchSize: number;
  createdIncidents: number;
  correlatedAlerts: number;
  deduplicatedAlerts: number;
  resolvedAlerts: number;
  incidentIds: string[];
  latencyMs: number;
  detail: string;
}

function parseCustomLabels(raw: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const part of raw.split(",")) {
    const trimmed = part.trim();
    if (!trimmed) continue;
    const eqIdx = trimmed.indexOf("=");
    if (eqIdx <= 0) continue;
    const key = trimmed.slice(0, eqIdx).trim();
    const val = trimmed.slice(eqIdx + 1).trim();
    if (key && val) {
      out[key] = val;
    }
  }
  return out;
}

function scenarioIcon(id: SimulatorScenarioId) {
  switch (id) {
    case "critical_incident":
    case "payment_outage":
      return <Flame className="h-3.5 w-3.5 text-rose-400" />;
    case "database_failure":
      return <Database className="h-3.5 w-3.5 text-amber-400" />;
    case "cpu_spike":
    case "memory_spike":
      return <Cpu className="h-3.5 w-3.5 text-orange-400" />;
    case "api_latency_spike":
      return <Gauge className="h-3.5 w-3.5 text-cyan-400" />;
    case "scale_100":
    case "scale_1000":
      return <Zap className="h-3.5 w-3.5 text-emerald-400" />;
    default:
      return <Layers className="h-3.5 w-3.5 text-cyan-400" />;
  }
}

function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(2)} s`;
}

function abortableSleep(ms: number, signal: AbortSignal): Promise<void> {
  if (ms <= 0) return Promise.resolve();
  return new Promise((resolve) => {
    const timer = window.setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      window.clearTimeout(timer);
      resolve();
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

export function AlertSimulatorPage() {
  const queryClient = useQueryClient();
  const user = useAuthStore((s) => s.user);
  const organization = useAuthStore((s) => s.organization);
  const isAdmin = isOrgAdminUser(user, organization);
  const orgSlug = organization?.slug ?? "";
  const prometheusWebhookUrl = orgSlug
    ? `${API_BASE_URL}/webhooks/prometheus/${orgSlug}`
    : `${API_BASE_URL}/alerts/webhook`;
  const isOffline = useUIStore((s) => s.isOffline);

  const [tab, setTab] = useState<"scenarios" | "webhook">("scenarios");
  const apiKey = useAuthStore((s) => s.simulatorApiKey);
  const setApiKey = useAuthStore((s) => s.setSimulatorApiKey);

  // Selected preset & tunable parameters
  const [selectedId, setSelectedId] = useState<SimulatorScenarioId>("duplicate_alerts");
  const [alertCount, setAlertCount] = useState<number>(10);
  const [batchSize, setBatchSize] = useState<number>(1);
  const [ratePerSec, setRatePerSec] = useState<number>(20); // 0 = Max / Unthrottled

  // Custom alert target & label overrides (optional layer over selected scenario)
  const [useOverrides, setUseOverrides] = useState(false);
  const [customService, setCustomService] = useState("checkout-api");
  const [customEnv, setCustomEnv] = useState("prod");
  const [customSeverity, setCustomSeverity] = useState<"critical" | "high" | "warning" | "info">(
    "critical",
  );
  const [customStatus, setCustomStatus] = useState<"firing" | "resolved">("firing");
  const [customAlertName, setCustomAlertName] = useState("");
  const [customLabelsText, setCustomLabelsText] = useState("team=platform, simulator=true");

  // Live run telemetry
  const [isRunning, setIsRunning] = useState(false);
  const [stats, setStats] = useState<RunStats>({
    alertsSent: 0,
    targetAlerts: 0,
    successfulRequests: 0,
    failedRequests: 0,
    duplicateAlerts: 0,
    correlatedAlerts: 0,
    resolvedAlerts: 0,
    incidentsCreated: 0,
    durationMs: 0,
  });
  const [resultingIncidentIds, setResultingIncidentIds] = useState<string[]>([]);
  const [logs, setLogs] = useState<RequestLogEntry[]>([]);
  const [runError, setRunError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  // Raw Webhook Tester state
  const [alertSource, setAlertSource] = useState("prometheus");
  const [idempotencyKey, setIdempotencyKey] = useState("");
  const [rawBody, setRawBody] = useState(RAW_PRESETS.prometheus.body);
  const [rawRes, setRawRes] = useState<{
    status: number;
    body: string;
    incidentIds: string[];
  } | null>(null);
  const [rawPending, setRawPending] = useState(false);

  const selectedScenario: SimulatorScenario =
    SIMULATOR_SCENARIOS.find((s) => s.id === selectedId) ?? SIMULATOR_SCENARIOS[0];

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const genKeyMut = useMutation({
    mutationFn: () =>
      createApiKey({
        name: `Alert Simulator (${new Date().toISOString().slice(11, 19)})`,
        enable_hmac: false,
      }),
    onSuccess: (created) => {
      setApiKey(created.plaintext_key);
      setRunError(null);
      void queryClient.invalidateQueries({ queryKey: ["api-keys"] });
    },
  });

  const handleSelectScenario = (scenario: SimulatorScenario) => {
    if (isRunning) return;
    setSelectedId(scenario.id);
    setAlertCount(scenario.defaultCount);
    setBatchSize(scenario.defaultBatchSize);
    setRatePerSec(scenario.defaultRatePerSec);
    setRunError(null);
  };

  const stopSimulation = () => {
    abortRef.current?.abort();
  };

  const runSimulation = async () => {
    if (isRunning) return;
    setRunError(null);

    const controller = new AbortController();
    abortRef.current = controller;
    const total = Math.max(1, Math.min(2000, Number(alertCount) || 1));
    const perReq = Math.max(1, Math.min(500, Number(batchSize) || 1));
    const runTag = Math.random().toString(36).slice(2, 6);
    const startMs = performance.now();

    let alertsSent = 0;
    let successfulRequests = 0;
    let failedRequests = 0;
    let duplicateAlerts = 0;
    let correlatedAlerts = 0;
    let resolvedAlerts = 0;
    let incidentsCreated = 0;
    const seenIncidentIds = new Set<string>();
    const parsedExtraLabels = useOverrides ? parseCustomLabels(customLabelsText) : {};

    setIsRunning(true);
    setLogs([]);
    setResultingIncidentIds([]);
    setStats({
      alertsSent: 0,
      targetAlerts: total,
      successfulRequests: 0,
      failedRequests: 0,
      duplicateAlerts: 0,
      correlatedAlerts: 0,
      resolvedAlerts: 0,
      incidentsCreated: 0,
      durationMs: 0,
    });

    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      "X-Alert-Source": "prometheus",
    };
    if (apiKey.trim()) {
      headers["Authorization"] = `Bearer ${apiKey.trim()}`;
    }

    let index = 0;
    let reqNum = 0;

    try {
      while (index < total && !controller.signal.aborted) {
        reqNum += 1;
        const countInChunk = Math.min(perReq, total - index);
        const nowIso = new Date().toISOString();
        const chunkAlerts = Array.from({ length: countInChunk }, (_, offset) => {
          const base = selectedScenario.buildAlert(index + offset, runTag, nowIso);
          if (!useOverrides) {
            return base;
          }
          return {
            ...base,
            status: customStatus,
            labels: {
              ...base.labels,
              ...(customService.trim() ? { service: customService.trim() } : {}),
              ...(customEnv.trim() ? { env: customEnv.trim() } : {}),
              severity: customSeverity,
              ...(customAlertName.trim() ? { alertname: customAlertName.trim() } : {}),
              ...parsedExtraLabels,
              simulator: "true",
            },
            ...(customStatus === "resolved" ? { endsAt: nowIso } : {}),
          };
        });
        index += countInChunk;

        const bodyJson = JSON.stringify(
          buildPrometheusWebhookBody(
            chunkAlerts,
            useOverrides ? customStatus : chunkAlerts[0]?.status,
          ),
        );
        const reqStart = performance.now();
        let entry: RequestLogEntry;

        try {
          const res = await fetch(prometheusWebhookUrl, {
            method: "POST",
            headers,
            body: bodyJson,
            signal: controller.signal,
          });
          const reqLatency = performance.now() - reqStart;
          alertsSent += countInChunk;

          if (res.ok) {
            const summary = (await res.json()) as IngestSummaryResponse;
            successfulRequests += 1;
            duplicateAlerts += summary.deduplicated_alerts ?? 0;
            correlatedAlerts += summary.attached_alerts ?? 0;
            resolvedAlerts += summary.resolved_alerts ?? 0;
            incidentsCreated += summary.created_incidents ?? 0;
            const batchIncIds = Array.from(
              new Set(
                (summary.outcomes ?? [])
                  .map((o) => o.incident_id)
                  .filter((id): id is string => Boolean(id)),
              ),
            );
            for (const incId of batchIncIds) {
              seenIncidentIds.add(incId);
            }
            if (batchIncIds.length > 0) {
              setResultingIncidentIds(Array.from(seenIncidentIds));
            }
            entry = {
              requestIndex: reqNum,
              status: res.status,
              ok: true,
              batchSize: countInChunk,
              createdIncidents: summary.created_incidents ?? 0,
              correlatedAlerts: summary.attached_alerts ?? 0,
              deduplicatedAlerts: summary.deduplicated_alerts ?? 0,
              resolvedAlerts: summary.resolved_alerts ?? 0,
              incidentIds: batchIncIds,
              latencyMs: reqLatency,
              detail: `Created ${summary.created_incidents ?? 0}, correlated ${summary.attached_alerts ?? 0}, deduped ${summary.deduplicated_alerts ?? 0}, resolved ${summary.resolved_alerts ?? 0}`,
            };
          } else {
            failedRequests += 1;
            const errText = await res.text();
            let errDetail = `HTTP ${res.status}`;
            try {
              const parsed = JSON.parse(errText) as { message?: string; detail?: string };
              errDetail = parsed.message || parsed.detail || errDetail;
            } catch {
              if (errText) errDetail = errText.slice(0, 120);
            }
            if (res.status === 401 && !runError) {
              setRunError(
                "Webhook returned HTTP 401 Unauthorized. Paste a valid Bearer API key or generate one above.",
              );
            } else if (res.status === 403 && !runError) {
              setRunError(
                errDetail ||
                  "Webhook rejected (HTTP 403 Forbidden): ensure Prometheus integration is enabled and the credential belongs to this organization.",
              );
            } else if (res.status === 429 && !runError) {
              setRunError(
                "Webhook rate limit reached (HTTP 429). Increase batch size or reduce generation rate.",
              );
            }
            entry = {
              requestIndex: reqNum,
              status: res.status,
              ok: false,
              batchSize: countInChunk,
              createdIncidents: 0,
              correlatedAlerts: 0,
              deduplicatedAlerts: 0,
              resolvedAlerts: 0,
              incidentIds: [],
              latencyMs: reqLatency,
              detail: errDetail,
            };
          }
        } catch (err) {
          if (controller.signal.aborted) break;
          const reqLatency = performance.now() - reqStart;
          alertsSent += countInChunk;
          failedRequests += 1;
          entry = {
            requestIndex: reqNum,
            status: 0,
            ok: false,
            batchSize: countInChunk,
            createdIncidents: 0,
            correlatedAlerts: 0,
            deduplicatedAlerts: 0,
            resolvedAlerts: 0,
            incidentIds: [],
            latencyMs: reqLatency,
            detail: err instanceof Error ? err.message : "Network error",
          };
        }

        const elapsed = performance.now() - startMs;
        setStats({
          alertsSent,
          targetAlerts: total,
          successfulRequests,
          failedRequests,
          duplicateAlerts,
          correlatedAlerts,
          resolvedAlerts,
          incidentsCreated,
          durationMs: elapsed,
        });
        setLogs((prev) => [entry, ...prev].slice(0, 30));

        if (index < total && ratePerSec > 0 && !controller.signal.aborted) {
          const delayMs = (countInChunk / ratePerSec) * 1000;
          await abortableSleep(delayMs, controller.signal);
        }
      }
    } finally {
      const finalDuration = performance.now() - startMs;
      setStats((prev) => ({ ...prev, durationMs: finalDuration }));
      setIsRunning(false);
      abortRef.current = null;
      void queryClient.invalidateQueries({ queryKey: ["incidents"] });
      void queryClient.invalidateQueries({ queryKey: ["alerts"] });
      void queryClient.invalidateQueries({ queryKey: ["analytics"] });
      void queryClient.invalidateQueries({ queryKey: ["integrations-status"] });
      void queryClient.invalidateQueries({ queryKey: ["prometheus-integration"] });
      void queryClient.invalidateQueries({ queryKey: ["prometheus-deliveries"] });
    }
  };

  const sendRawWebhook = async () => {
    setRawPending(true);
    try {
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (apiKey.trim()) headers["Authorization"] = `Bearer ${apiKey.trim()}`;
      if (alertSource.trim()) headers["X-Alert-Source"] = alertSource.trim();
      if (idempotencyKey.trim()) headers["Idempotency-Key"] = idempotencyKey.trim();

      const res = await fetch(`${API_BASE_URL}/alerts/webhook`, {
        method: "POST",
        headers,
        body: rawBody,
      });
      const text = await res.text();
      let formatted = text;
      let rawIncIds: string[] = [];
      try {
        const parsed = JSON.parse(text) as Partial<IngestSummaryResponse>;
        formatted = JSON.stringify(parsed, null, 2);
        rawIncIds = Array.from(
          new Set(
            (parsed.outcomes ?? [])
              .map((o) => o.incident_id)
              .filter((id): id is string => Boolean(id)),
          ),
        );
      } catch {
        // preserve raw text
      }
      setRawRes({ status: res.status, body: formatted, incidentIds: rawIncIds });
      if (res.ok) {
        void queryClient.invalidateQueries({ queryKey: ["incidents"] });
        void queryClient.invalidateQueries({ queryKey: ["alerts"] });
        void queryClient.invalidateQueries({ queryKey: ["analytics"] });
        void queryClient.invalidateQueries({ queryKey: ["integrations-status"] });
      }
      void queryClient.invalidateQueries({ queryKey: ["prometheus-integration"] });
      void queryClient.invalidateQueries({ queryKey: ["prometheus-deliveries"] });
    } finally {
      setRawPending(false);
    }
  };

  const progressPct =
    stats.targetAlerts > 0 ? Math.min(100, Math.round((stats.alertsSent / stats.targetAlerts) * 100)) : 0;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-bold text-white">Alert Simulator</h1>
            <span
              data-testid="simulator-demo-badge"
              className="inline-flex items-center gap-1 rounded-full border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-cyan-200"
            >
              <FlaskConical className="h-3 w-3" /> Test / Demo Pipeline Mode
            </span>
          </div>
          <p className="text-xs text-slate-400">
            Generate single, duplicate, correlated, resolved, or high-volume Prometheus webhook
            alerts directly through{" "}
            <code className="text-cyan-300">
              POST {orgSlug ? `/api/v1/webhooks/prometheus/${orgSlug}` : "/api/v1/alerts/webhook"}
            </code>
            .
          </p>
        </div>

        <div className="flex rounded-lg border border-slate-800 bg-slate-900 p-1 text-xs">
          <button
            type="button"
            onClick={() => setTab("scenarios")}
            className={`rounded-md px-3 py-1.5 font-medium ${
              tab === "scenarios" ? "bg-cyan-600 text-white" : "text-slate-400 hover:text-white"
            }`}
          >
            Scenario &amp; Load Runner
          </button>
          <button
            type="button"
            onClick={() => setTab("webhook")}
            className={`rounded-md px-3 py-1.5 font-medium ${
              tab === "webhook" ? "bg-cyan-600 text-white" : "text-slate-400 hover:text-white"
            }`}
          >
            Raw Payload Tester
          </button>
        </div>
      </div>

      {/* Shared Webhook API Key Bar */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-[260px] flex-1 items-center gap-2">
            <KeyRound className="h-4 w-4 shrink-0 text-cyan-400" />
            <input
              type="password"
              aria-label="Webhook Bearer API Key"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="Paste Webhook Bearer API Key (itk_live_...) for /api/v1/alerts/webhook"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
            />
          </div>
          {isAdmin ? (
            <button
              type="button"
              disabled={genKeyMut.isPending}
              onClick={() => genKeyMut.mutate()}
              className="inline-flex min-h-[38px] items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-3.5 py-2 font-semibold text-cyan-200 hover:bg-cyan-500/20 disabled:opacity-50"
            >
              <KeyRound className="h-3.5 w-3.5" />
              {genKeyMut.isPending ? "Generating..." : "Generate Simulator API Key"}
            </button>
          ) : null}
        </div>
        {!apiKey.trim() ? (
          <p className="mt-2 text-[11px] text-amber-300">
            Webhook ingestion requires a Bearer API key (<code>ingest:alerts</code> scope).{" "}
            {isAdmin
              ? "Click 'Generate Simulator API Key' to create and bind one for this session."
              : "Ask an admin for an API key or create one in Integrations."}
          </p>
        ) : null}
        {genKeyMut.isError ? (
          <p className="mt-2 text-[11px] text-rose-300">{genKeyMut.error.message}</p>
        ) : null}
      </div>

      {tab === "scenarios" ? (
        <div className="space-y-5">
          {/* Live KPI Counters */}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-8">
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
              <div className="text-[11px] uppercase tracking-wide text-slate-400">Alerts Sent</div>
              <div className="mt-1 text-2xl font-bold text-white" data-testid="stat-alerts-sent">
                {stats.alertsSent}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
              <div className="text-[11px] uppercase tracking-wide text-slate-400">
                Successful Requests
              </div>
              <div
                className="mt-1 text-2xl font-bold text-emerald-400"
                data-testid="stat-successful-requests"
              >
                {stats.successfulRequests}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
              <div className="text-[11px] uppercase tracking-wide text-slate-400">
                Failed Requests
              </div>
              <div
                className="mt-1 text-2xl font-bold text-rose-400"
                data-testid="stat-failed-requests"
              >
                {stats.failedRequests}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
              <div className="text-[11px] uppercase tracking-wide text-slate-400">
                Duplicate Alerts
              </div>
              <div
                className="mt-1 text-2xl font-bold text-amber-300"
                data-testid="stat-duplicate-alerts"
              >
                {stats.duplicateAlerts}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
              <div className="text-[11px] uppercase tracking-wide text-slate-400">
                Correlated Alerts
              </div>
              <div
                className="mt-1 text-2xl font-bold text-indigo-300"
                data-testid="stat-correlated-alerts"
              >
                {stats.correlatedAlerts}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
              <div className="text-[11px] uppercase tracking-wide text-slate-400">
                Incidents Created
              </div>
              <div
                className="mt-1 text-2xl font-bold text-cyan-300"
                data-testid="stat-incidents-created"
              >
                {stats.incidentsCreated}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
              <div className="text-[11px] uppercase tracking-wide text-slate-400">
                Resolved Alerts
              </div>
              <div
                className="mt-1 text-2xl font-bold text-emerald-300"
                data-testid="stat-resolved-alerts"
              >
                {stats.resolvedAlerts}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
              <div className="flex items-center gap-1 text-[11px] uppercase tracking-wide text-slate-400">
                <Clock className="h-3 w-3" /> Duration
              </div>
              <div
                className="mt-1 text-2xl font-bold text-slate-100"
                data-testid="stat-processing-duration"
              >
                {formatDuration(stats.durationMs)}
              </div>
            </div>
          </div>

          {resultingIncidentIds.length > 0 ? (
            <div
              data-testid="simulator-incident-links"
              className="flex flex-wrap items-center gap-2 rounded-xl border border-cyan-500/30 bg-cyan-500/5 p-3 text-xs"
            >
              <span className="font-semibold text-cyan-200">
                Resulting Incident IDs ({resultingIncidentIds.length}):
              </span>
              {resultingIncidentIds.slice(0, 12).map((incId) => (
                <Link
                  key={incId}
                  to={`/incidents/${incId}`}
                  className="inline-flex items-center gap-1 rounded-md border border-cyan-500/40 bg-slate-950 px-2 py-1 font-mono text-[11px] text-cyan-300 hover:bg-cyan-500/20"
                >
                  {incId.slice(0, 8)} <ExternalLink className="h-3 w-3" />
                </Link>
              ))}
            </div>
          ) : null}

          <div className="grid grid-cols-1 gap-5 xl:grid-cols-12">
            {/* Scenario Picker + Rate Config */}
            <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/70 p-5 text-xs xl:col-span-7">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold text-white">Scenario Presets</h2>
                <span className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-0.5 text-[11px] text-slate-300">
                  Target: {selectedScenario.label}
                </span>
              </div>

              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {SIMULATOR_SCENARIOS.map((sc) => {
                  const active = sc.id === selectedId;
                  return (
                    <button
                      key={sc.id}
                      type="button"
                      disabled={isRunning}
                      onClick={() => handleSelectScenario(sc)}
                      className={`flex flex-col items-start rounded-lg border p-3 text-left transition ${
                        active
                          ? "border-cyan-500 bg-cyan-500/15 text-white"
                          : "border-slate-800 bg-slate-950/70 text-slate-300 hover:border-slate-700 hover:text-white"
                      } disabled:opacity-60`}
                    >
                      <div className="flex w-full items-center justify-between gap-1 font-semibold">
                        <span className="flex items-center gap-1.5">
                          {scenarioIcon(sc.id)}
                          {sc.label}
                        </span>
                      </div>
                      <span className="mt-1 text-[11px] text-slate-400">{sc.description}</span>
                    </button>
                  );
                })}
              </div>

              <div className="grid grid-cols-1 gap-3 border-t border-slate-800 pt-4 sm:grid-cols-3">
                <div>
                  <label htmlFor="sim-alert-count" className="mb-1 block text-slate-400">
                    Total Alerts (1–2,000)
                  </label>
                  <input
                    id="sim-alert-count"
                    type="number"
                    min={1}
                    max={2000}
                    disabled={isRunning}
                    value={alertCount}
                    onChange={(e) => setAlertCount(Number(e.target.value))}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                  />
                </div>
                <div>
                  <label htmlFor="sim-batch-size" className="mb-1 block text-slate-400">
                    Alerts / Webhook Request
                  </label>
                  <select
                    id="sim-batch-size"
                    disabled={isRunning}
                    value={batchSize}
                    onChange={(e) => setBatchSize(Number(e.target.value))}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
                  >
                    <option value={1}>1 (Individual HTTP POST)</option>
                    <option value={5}>5 alerts / request</option>
                    <option value={10}>10 alerts / request</option>
                    <option value={25}>25 alerts / request</option>
                    <option value={50}>50 alerts / request</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="sim-rate" className="mb-1 block text-slate-400">
                    Alert Generation Rate (alerts/sec)
                  </label>
                  <div className="flex items-center gap-2">
                    <input
                      id="sim-rate"
                      type="number"
                      min={0}
                      max={1000}
                      disabled={isRunning}
                      value={ratePerSec}
                      onChange={(e) => setRatePerSec(Math.max(0, Number(e.target.value)))}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                    />
                    <span className="shrink-0 text-[11px] text-slate-400">
                      {ratePerSec === 0 ? "Max Burst" : `${ratePerSec}/s`}
                    </span>
                  </div>
                </div>
              </div>

              {/* Custom Alert Parameters / Resolved State Overrides */}
              <div className="space-y-3 rounded-lg border border-slate-800 bg-slate-950/70 p-3.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2 font-semibold text-slate-200">
                    <SlidersHorizontal className="h-3.5 w-3.5 text-cyan-400" />
                    Custom Service, Severity, Labels &amp; Resolved Overrides
                  </div>
                  <label className="flex items-center gap-1.5 text-[11px] text-cyan-300">
                    <input
                      type="checkbox"
                      disabled={isRunning}
                      checked={useOverrides}
                      onChange={(e) => setUseOverrides(e.target.checked)}
                    />
                    Apply Custom Overrides
                  </label>
                </div>

                {useOverrides ? (
                  <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                    <div>
                      <label htmlFor="sim-custom-service" className="mb-1 block text-slate-400">
                        Service
                      </label>
                      <select
                        id="sim-custom-service"
                        disabled={isRunning}
                        value={customService}
                        onChange={(e) => setCustomService(e.target.value)}
                        className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                      >
                        <option value="checkout-api">checkout-api</option>
                        <option value="payment-gateway">payment-gateway</option>
                        <option value="postgres-primary">postgres-primary</option>
                        <option value="api-gateway">api-gateway</option>
                        <option value="order-processor">order-processor</option>
                        <option value="auth-service">auth-service</option>
                      </select>
                    </div>
                    <div>
                      <label htmlFor="sim-custom-env" className="mb-1 block text-slate-400">
                        Environment
                      </label>
                      <select
                        id="sim-custom-env"
                        disabled={isRunning}
                        value={customEnv}
                        onChange={(e) => setCustomEnv(e.target.value)}
                        className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                      >
                        <option value="prod">prod</option>
                        <option value="staging">staging</option>
                        <option value="dev">dev</option>
                      </select>
                    </div>
                    <div>
                      <label htmlFor="sim-custom-severity" className="mb-1 block text-slate-400">
                        Alert Severity
                      </label>
                      <select
                        id="sim-custom-severity"
                        disabled={isRunning}
                        value={customSeverity}
                        onChange={(e) =>
                          setCustomSeverity(
                            e.target.value as "critical" | "high" | "warning" | "info",
                          )
                        }
                        className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                      >
                        <option value="critical">critical (P1)</option>
                        <option value="high">high (P2)</option>
                        <option value="warning">warning (P3)</option>
                        <option value="info">info (P4)</option>
                      </select>
                    </div>
                    <div>
                      <label htmlFor="sim-custom-status" className="mb-1 block text-slate-400">
                        Alert Status
                      </label>
                      <select
                        id="sim-custom-status"
                        disabled={isRunning}
                        value={customStatus}
                        onChange={(e) =>
                          setCustomStatus(e.target.value as "firing" | "resolved")
                        }
                        className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                      >
                        <option value="firing">firing</option>
                        <option value="resolved">resolved</option>
                      </select>
                    </div>
                    <div>
                      <label htmlFor="sim-custom-alertname" className="mb-1 block text-slate-400">
                        Alert Name Override
                      </label>
                      <input
                        id="sim-custom-alertname"
                        disabled={isRunning}
                        value={customAlertName}
                        onChange={(e) => setCustomAlertName(e.target.value)}
                        placeholder="Optional (defaults to scenario)"
                        className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-white"
                      />
                    </div>
                    <div>
                      <label htmlFor="sim-custom-labels" className="mb-1 block text-slate-400">
                        Custom Labels (k=v)
                      </label>
                      <input
                        id="sim-custom-labels"
                        disabled={isRunning}
                        value={customLabelsText}
                        onChange={(e) => setCustomLabelsText(e.target.value)}
                        placeholder="team=payments, region=us-east-1"
                        className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-white"
                      />
                    </div>
                  </div>
                ) : null}
              </div>

              {stats.targetAlerts > 0 ? (
                <div className="space-y-1">
                  <div className="flex justify-between text-[11px] text-slate-400">
                    <span>Execution Progress</span>
                    <span>
                      {stats.alertsSent} / {stats.targetAlerts} ({progressPct}%)
                    </span>
                  </div>
                  <div className="h-2 w-full overflow-hidden rounded-full bg-slate-950">
                    <div
                      className="h-full bg-cyan-500 transition-all"
                      style={{ width: `${progressPct}%` }}
                    />
                  </div>
                </div>
              ) : null}

              {isOffline ? (
                <div className="flex items-start gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-rose-200">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                  <span>
                    Offline mode active — alert simulation requires FastAPI backend connectivity.
                  </span>
                </div>
              ) : null}

              {runError ? (
                <div className="flex items-start gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-rose-200">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                  <span>{runError}</span>
                </div>
              ) : null}

              <div className="flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  disabled={isRunning || isOffline}
                  onClick={() => void runSimulation()}
                  className="inline-flex min-h-[40px] items-center gap-2 rounded-lg bg-cyan-600 px-4 py-2 font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
                >
                  <Play className="h-3.5 w-3.5" />
                  {isRunning ? "Running Simulation..." : `Run ${selectedScenario.label}`}
                </button>
                {isRunning ? (
                  <button
                    type="button"
                    onClick={stopSimulation}
                    className="inline-flex min-h-[40px] items-center gap-2 rounded-lg border border-rose-500/40 bg-rose-500/15 px-4 py-2 font-semibold text-rose-200 hover:bg-rose-500/25"
                  >
                    <Square className="h-3.5 w-3.5" /> Stop Run
                  </button>
                ) : null}
              </div>
            </div>

            {/* Live Webhook Response Stream */}
            <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/70 p-5 text-xs xl:col-span-5">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 text-sm font-semibold text-white">
                  <Activity className="h-4 w-4 text-cyan-400" />
                  Webhook Delivery Stream
                </div>
                <span className="text-[11px] text-slate-400">Latest {logs.length} requests</span>
              </div>

              {logs.length === 0 ? (
                <div className="rounded-lg border border-dashed border-slate-800 bg-slate-950/60 p-6 text-center text-slate-500">
                  Run a scenario to observe real HTTP responses from{" "}
                  <code>/api/v1/alerts/webhook</code>.
                </div>
              ) : (
                <div className="max-h-[380px] space-y-2 overflow-y-auto pr-1">
                  {logs.map((entry) => (
                    <div
                      key={entry.requestIndex}
                      className="flex items-start justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950 p-2.5"
                    >
                      <div className="min-w-0">
                        <div className="flex items-center gap-2 font-mono text-[11px]">
                          {entry.ok ? (
                            <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                          ) : (
                            <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
                          )}
                          <span className="text-slate-300">Req #{entry.requestIndex}</span>
                          <span
                            className={`rounded px-1.5 py-0.5 font-semibold ${
                              entry.ok
                                ? "bg-emerald-500/20 text-emerald-300"
                                : "bg-rose-500/20 text-rose-300"
                            }`}
                          >
                            HTTP {entry.status || "ERR"}
                          </span>
                          <span className="text-slate-500">{entry.batchSize} alert(s)</span>
                        </div>
                        <div className="mt-1 truncate text-[11px] text-slate-400">
                          {entry.detail}
                        </div>
                      </div>
                      <div className="shrink-0 text-right font-mono text-[11px] text-slate-400">
                        {Math.round(entry.latencyMs)} ms
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      ) : (
        <div className="max-w-3xl space-y-4 rounded-xl border border-slate-800 bg-slate-900/70 p-5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm font-semibold text-white">
              <Webhook className="h-4 w-4 text-cyan-400" />
              Direct POST /api/v1/alerts/webhook Tester
            </div>
            <div className="flex flex-wrap gap-1.5">
              {Object.entries(RAW_PRESETS).map(([k, p]) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => {
                    setRawBody(p.body);
                    setAlertSource(p.source);
                  }}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-[11px] text-slate-300 hover:border-cyan-500/40 hover:text-white"
                >
                  {p.label}
                </button>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <input
              value={alertSource}
              onChange={(e) => setAlertSource(e.target.value)}
              placeholder="X-Alert-Source"
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
            />
            <input
              value={idempotencyKey}
              onChange={(e) => setIdempotencyKey(e.target.value)}
              placeholder="Idempotency-Key (optional)"
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
            />
          </div>

          <textarea
            rows={10}
            value={rawBody}
            onChange={(e) => setRawBody(e.target.value)}
            className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 font-mono text-[11px] text-slate-200"
          />

          <button
            type="button"
            disabled={rawPending}
            onClick={() => void sendRawWebhook()}
            className="inline-flex min-h-[40px] items-center gap-2 rounded-lg bg-cyan-600 px-4 py-2 font-semibold text-white hover:bg-cyan-500"
          >
            <Send className="h-3.5 w-3.5" />
            {rawPending ? "Sending..." : "Execute Webhook Request"}
          </button>

          {rawRes ? (
            <div className="rounded-xl border border-slate-800 bg-slate-950 p-3">
              <div className="mb-1.5 flex items-center justify-between">
                <span className="font-semibold text-slate-300">Response</span>
                <span
                  className={`rounded px-2 py-0.5 font-mono font-semibold ${
                    rawRes.status >= 200 && rawRes.status < 300
                      ? "bg-emerald-500/20 text-emerald-300"
                      : "bg-rose-500/20 text-rose-300"
                  }`}
                >
                  HTTP {rawRes.status}
                </span>
              </div>
                <pre className="max-h-60 overflow-auto font-mono text-[11px] text-slate-300">
                {rawRes.body}
              </pre>
              {rawRes.incidentIds.length > 0 ? (
                <div className="mt-2 flex flex-wrap items-center gap-1.5 border-t border-slate-800 pt-2">
                  <span className="text-[11px] text-slate-400">Resulting Incidents:</span>
                  {rawRes.incidentIds.map((incId) => (
                    <Link
                      key={incId}
                      to={`/incidents/${incId}`}
                      className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-cyan-300 hover:bg-cyan-500/20"
                    >
                      {incId.slice(0, 8)} <ExternalLink className="h-3 w-3" />
                    </Link>
                  ))}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
}
