import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Copy, KeyRound, Play, Terminal } from "lucide-react";

import { createApiKey } from "../../api/auth";
import { API_BASE_URL } from "../../api/client";
import { useAuthStore } from "../../stores/authStore";
import type { PrometheusStatus } from "../../types/api";

interface Props {
  statusData?: PrometheusStatus;
  isLoading: boolean;
  onSwitchToKeysTab: () => void;
}

export function PrometheusIntegrationPanel({
  statusData,
  isLoading,
  onSwitchToKeysTab,
}: Props) {
  const queryClient = useQueryClient();
  const isAdmin = useAuthStore((s) => s.user?.role === "admin");
  const testApiKey = useAuthStore((s) => s.simulatorApiKey);
  const setTestApiKey = useAuthStore((s) => s.setSimulatorApiKey);

  const [probeStatus, setProbeStatus] = useState<"firing" | "resolved">("firing");
  const [probeInstance, setProbeInstance] = useState("probe-alertmanager-01");
  const [testPending, setTestPending] = useState(false);
  const [testResult, setTestResult] = useState<{ status: number; body: string } | null>(null);
  const [copiedBlock, setCopiedBlock] = useState<string | null>(null);

  const origin = typeof window !== "undefined" ? window.location.origin : "http://localhost:5173";

  const alertmanagerYaml = `global:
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
      - url: "${origin}/api/v1/alerts/webhook"
        send_resolved: true
        http_config:
          authorization:
            type: Bearer
            credentials: "<INTELLITRIAGE_API_KEY>"`;

  const prometheusYaml = `global:
  scrape_interval: 15s

alerting:
  alertmanagers:
    - static_configs:
        - targets: ["alertmanager:9093"]

scrape_configs:
  - job_name: "intellitriage-backend"
    metrics_path: "/metrics"
    static_configs:
      - targets: ["localhost:8000"]`;

  const genKeyMut = useMutation({
    mutationFn: () =>
      createApiKey({
        name: `Prometheus Integration (${new Date().toISOString().slice(11, 19)})`,
        enable_hmac: false,
      }),
    onSuccess: (created) => {
      setTestApiKey(created.plaintext_key);
      void queryClient.invalidateQueries({ queryKey: ["api-keys"] });
      void queryClient.invalidateQueries({ queryKey: ["integrations-status"] });
    },
  });

  const handleCopy = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedBlock(id);
      window.setTimeout(() => setCopiedBlock(null), 1500);
    } catch {
      // Clipboard unavailable in headless environments
    }
  };

  const runPrometheusWebhookTest = async () => {
    setTestPending(true);
    try {
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
        "X-Alert-Source": "prometheus",
      };
      if (testApiKey.trim()) {
        headers["Authorization"] = `Bearer ${testApiKey.trim()}`;
      }
      const nowIso = new Date().toISOString();
      const res = await fetch(`${API_BASE_URL}/alerts/webhook`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          version: "4",
          status: probeStatus,
          receiver: "intellitriage-webhook",
          commonLabels: { env: "prod", cluster: "us-east-1", service: "checkout-api" },
          alerts: [
            {
              status: probeStatus,
              labels: {
                alertname: "PrometheusIntegrationProbe",
                severity: "warning",
                service: "checkout-api",
                instance: probeInstance.trim() || "probe-alertmanager-01",
              },
              annotations: {
                summary:
                  probeStatus === "resolved"
                    ? "Prometheus Alertmanager integration probe cleared"
                    : "Prometheus Alertmanager integration connectivity probe",
                description: "Sent from IntelliTriage Prometheus Integration Test",
              },
              startsAt: nowIso,
              ...(probeStatus === "resolved" ? { endsAt: nowIso } : {}),
            },
          ],
        }),
      });
      const raw = await res.text();
      let formatted = raw;
      try {
        formatted = JSON.stringify(JSON.parse(raw), null, 2);
      } catch {
        // leave plain
      }
      setTestResult({ status: res.status, body: formatted });
      if (res.ok) {
        void queryClient.invalidateQueries({ queryKey: ["integrations-status"] });
        void queryClient.invalidateQueries({ queryKey: ["alerts"] });
        void queryClient.invalidateQueries({ queryKey: ["incidents"] });
      }
    } finally {
      setTestPending(false);
    }
  };

  const badgeClass =
    statusData?.status === "connected"
      ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
      : statusData?.status === "ready"
        ? "border-cyan-500/40 bg-cyan-500/15 text-cyan-300"
        : "border-amber-500/40 bg-amber-500/15 text-amber-300";

  return (
    <div className="space-y-5 text-xs">
      {/* Live Connection Status */}
      <div className="grid grid-cols-1 gap-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 md:grid-cols-4">
        <div>
          <div className="text-[11px] uppercase text-slate-400">Connection Status</div>
          <div className="mt-1.5">
            {isLoading ? (
              <span className="text-slate-400">Checking...</span>
            ) : (
              <span
                data-testid="prometheus-connection-status"
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 font-semibold uppercase ${badgeClass}`}
              >
                <CheckCircle2 className="h-3.5 w-3.5" />
                {statusData?.status ?? "unconfigured"}
              </span>
            )}
          </div>
        </div>
        <div>
          <div className="text-[11px] uppercase text-slate-400">Active Webhook API Keys</div>
          <div className="mt-1 text-lg font-bold text-white">
            {statusData?.active_api_keys ?? 0}
          </div>
        </div>
        <div>
          <div className="text-[11px] uppercase text-slate-400">Prometheus Alerts Ingested</div>
          <div className="mt-1 text-lg font-bold text-cyan-300">
            {statusData?.ingested_alerts ?? 0}
          </div>
        </div>
        <div>
          <div className="text-[11px] uppercase text-slate-400">Last Webhook Received</div>
          <div className="mt-1 font-mono text-[11px] text-slate-300">
            {statusData?.last_received_at
              ? new Date(statusData.last_received_at).toLocaleString()
              : "No alerts ingested yet"}
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-12">
        {/* Connection Instructions + Config Snippets */}
        <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 xl:col-span-6">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-semibold text-white">
              <Terminal className="h-4 w-4 text-cyan-400" />
              Webhook Connection Instructions
            </div>
            <button
              type="button"
              onClick={onSwitchToKeysTab}
              className="rounded border border-slate-700 px-2.5 py-1 text-[11px] text-cyan-300 hover:border-cyan-500/40"
            >
              Manage API Keys
            </button>
          </div>

          <ol className="list-inside list-decimal space-y-1.5 text-slate-300">
            <li>
              Generate an API key with <code className="text-cyan-300">ingest:alerts</code> scope in
              the Webhook API Keys tab.
            </li>
            <li>
              Configure Alertmanager <code className="text-cyan-300">webhook_configs</code> to{" "}
              <code className="text-cyan-300">POST {origin}/api/v1/alerts/webhook</code>.
            </li>
            <li>
              Include <code className="text-cyan-300">Authorization: Bearer &lt;API_KEY&gt;</code>{" "}
              and keep <code className="text-cyan-300">send_resolved: true</code> for auto-resolve.
            </li>
          </ol>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-slate-200">alertmanager.yml</span>
              <button
                type="button"
                onClick={() => void handleCopy("am", alertmanagerYaml)}
                className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300 hover:text-white"
              >
                <Copy className="h-3 w-3" /> {copiedBlock === "am" ? "Copied" : "Copy"}
              </button>
            </div>
            <pre className="overflow-x-auto rounded-lg bg-slate-950 p-3 font-mono text-[11px] text-slate-300">
              {alertmanagerYaml}
            </pre>
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-slate-200">prometheus.yml (Alerting &amp; Scrape)</span>
              <button
                type="button"
                onClick={() => void handleCopy("prom", prometheusYaml)}
                className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300 hover:text-white"
              >
                <Copy className="h-3 w-3" /> {copiedBlock === "prom" ? "Copied" : "Copy"}
              </button>
            </div>
            <pre className="overflow-x-auto rounded-lg bg-slate-950 p-3 font-mono text-[11px] text-slate-300">
              {prometheusYaml}
            </pre>
          </div>
        </div>

        {/* Payload Mapping + Integration Test */}
        <div className="space-y-5 xl:col-span-6">
          <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-5">
            <h2 className="text-sm font-semibold text-white">Alertmanager v4 Payload Mapping</h2>
            <div className="overflow-x-auto rounded-lg border border-slate-800">
              <table className="w-full text-left text-[11px]">
                <thead className="bg-slate-950 text-slate-400">
                  <tr>
                    <th className="px-3 py-2">Prometheus Field</th>
                    <th className="px-3 py-2">IntelliTriage Field</th>
                    <th className="px-3 py-2">Purpose</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800 bg-slate-900/40 text-slate-300">
                  {(statusData?.payload_mapping ?? []).map((row) => (
                    <tr key={row.prometheus_field}>
                      <td className="px-3 py-2 font-mono text-cyan-300">{row.prometheus_field}</td>
                      <td className="px-3 py-2 font-mono text-emerald-300">
                        {row.intellitriage_field}
                      </td>
                      <td className="px-3 py-2">{row.purpose}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-5">
            <h2 className="text-sm font-semibold text-white">Live Integration Test</h2>
            <p className="text-slate-400">
              Sends an actual Alertmanager v4 probe to{" "}
              <code className="text-cyan-300">/api/v1/alerts/webhook</code> and shows the response.
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="password"
                value={testApiKey}
                onChange={(e) => setTestApiKey(e.target.value)}
                placeholder="Bearer API key (itk_live_...)"
                className="min-w-[210px] flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
              />
              {isAdmin ? (
                <button
                  type="button"
                  disabled={genKeyMut.isPending}
                  onClick={() => genKeyMut.mutate()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-200 hover:border-cyan-500/40"
                >
                  <KeyRound className="h-3.5 w-3.5 text-cyan-400" /> Generate Key
                </button>
              ) : null}
              <select
                aria-label="Prometheus probe status"
                value={probeStatus}
                onChange={(e) => setProbeStatus(e.target.value as "firing" | "resolved")}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
              >
                <option value="firing">Status: firing</option>
                <option value="resolved">Status: resolved</option>
              </select>
              <input
                aria-label="Probe instance"
                value={probeInstance}
                onChange={(e) => setProbeInstance(e.target.value)}
                placeholder="Instance (probe-01)"
                className="w-40 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 font-mono text-white"
              />
              <button
                type="button"
                disabled={testPending}
                onClick={() => void runPrometheusWebhookTest()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-600 px-3.5 py-2 font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
              >
                <Play className="h-3.5 w-3.5" />
                {testPending ? "Testing..." : "Test Prometheus Webhook"}
              </button>
            </div>

            {testResult ? (
              <div className="rounded-lg border border-slate-800 bg-slate-950 p-3">
                <div className="mb-1 flex items-center justify-between">
                  <span className="font-semibold text-slate-300">Webhook Test Response</span>
                  <span
                    className={`rounded px-2 py-0.5 font-mono font-semibold ${
                      testResult.status >= 200 && testResult.status < 300
                        ? "bg-emerald-500/20 text-emerald-300"
                        : "bg-rose-500/20 text-rose-300"
                    }`}
                  >
                    HTTP {testResult.status}
                  </span>
                </div>
                <pre className="max-h-48 overflow-auto font-mono text-[11px] text-slate-300">
                  {testResult.body}
                </pre>
              </div>
            ) : null}
          </div>
        </div>
      </div>
    </div>
  );
}
