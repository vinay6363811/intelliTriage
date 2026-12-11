import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  Key,
  Power,
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  Trash2,
  XCircle,
} from "lucide-react";

import { createApiKey } from "../../api/auth";
import { API_BASE_URL } from "../../api/client";
import {
  createPrometheusCredential,
  fetchPrometheusDeliveries,
  fetchPrometheusIntegration,
  revokePrometheusCredential,
  rotatePrometheusCredential,
  testPrometheusConnection,
  togglePrometheusCredential,
  updatePrometheusConfig,
} from "../../api/operations";
import {
  canOperateIntegrations,
  isOrgAdminUser,
  useAuthStore,
} from "../../stores/authStore";
import type {
  IntegrationCredentialCreated,
  PrometheusConnectionTestResult,
  PrometheusStatus,
} from "../../types/api";

interface Props {
  statusData?: PrometheusStatus;
  promData?: PrometheusStatus;
  isLoading: boolean;
  onSwitchToKeysTab?: () => void;
}

const PORTAL_STATUS_STYLES: Record<
  PrometheusStatus["status"],
  { label: string; className: string }
> = {
  connected: {
    label: "Connected",
    className: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  },
  ready: {
    label: "Ready",
    className: "border-cyan-500/40 bg-cyan-500/15 text-cyan-300",
  },
  disabled: {
    label: "Disabled",
    className: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  },
  unconfigured: {
    label: "Unconfigured",
    className: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  },
};

const DELIVERY_STATUS_STYLES: Record<"succeeded" | "rejected" | "failed", string> = {
  succeeded: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  rejected: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  failed: "border-rose-500/40 bg-rose-500/15 text-rose-300",
};

function buildAlertmanagerConfig(webhookUrl: string, orgSlug: string): string {
  const receiverName = orgSlug ? `intellitriage-${orgSlug}` : "intellitriage-webhook";
  return [
    "global:",
    "  resolve_timeout: 5m",
    "",
    "route:",
    `  receiver: "${receiverName}"`,
    "  group_by: ['alertname', 'service', 'env', 'cluster']",
    "  group_wait: 15s",
    "  group_interval: 1m",
    "  repeat_interval: 5m",
    "",
    "receivers:",
    `  - name: "${receiverName}"`,
    "    webhook_configs:",
    `      - url: "${webhookUrl}"`,
    "        send_resolved: true",
    "        http_config:",
    "          authorization:",
    "            type: Bearer",
    "            credentials: \"<YOUR_ORG_PROMETHEUS_CREDENTIAL>\"",
    "        # Optional replay/correlation headers:",
    "        # http_config proxy / TLS verify enabled in production",
  ].join("\n");
}

function extractProbeErrorMessage(body: unknown, status: number): string | null {
  if (status >= 200 && status < 300) return null;
  if (body && typeof body === "object") {
    const record = body as Record<string, unknown>;
    if (typeof record.message === "string" && record.message) return record.message;
    if (typeof record.detail === "string" && record.detail) return record.detail;
    if (typeof record.error === "string" && record.error) return record.error;
  }
  return status === 0 ? "Network request failed" : `Webhook request rejected with HTTP ${status}`;
}

function CopyButton({
  fieldKey,
  copiedField,
  value,
  label,
  onCopy,
}: {
  fieldKey: string;
  copiedField: string | null;
  value: string;
  label: string;
  onCopy: (key: string, val: string) => void;
}) {
  const isCopied = copiedField === fieldKey;
  return (
    <button
      type="button"
      onClick={() => onCopy(fieldKey, value)}
      className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-2 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-700"
    >
      {isCopied ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
      {isCopied ? "Copied" : label}
    </button>
  );
}

export function PrometheusIntegrationPanel({
  statusData,
  promData,
  isLoading,
  onSwitchToKeysTab,
}: Props) {
  const effectiveStatus = statusData ?? promData;
  const queryClient = useQueryClient();
  const user = useAuthStore((s) => s.user);
  const organization = useAuthStore((s) => s.organization);
  const simulatorApiKey = useAuthStore((s) => s.simulatorApiKey);
  const setSimulatorApiKey = useAuthStore((s) => s.setSimulatorApiKey);

  const isOrgAdmin = isOrgAdminUser(user, organization);
  const canOperate = canOperateIntegrations(user, organization);

  const [credName, setCredName] = useState("Prometheus Alertmanager");
  const [enableHmac, setEnableHmac] = useState(false);
  const [createdCred, setCreatedCred] = useState<IntegrationCredentialCreated | null>(null);
  const [confirmRevokeId, setConfirmRevokeId] = useState<string | null>(null);
  const [portalError, setPortalError] = useState<string | null>(null);
  const [copiedField, setCopiedField] = useState<string | null>(null);

  const [verifyResult, setVerifyResult] = useState<PrometheusConnectionTestResult | null>(null);
  const [probeStatus, setProbeStatus] = useState<"firing" | "resolved">("firing");
  const [probeService, setProbeService] = useState("checkout-api");
  const [probeResult, setProbeResult] = useState<{
    status: number;
    body: unknown;
  } | null>(null);
  const [probeBusy, setProbeBusy] = useState(false);

  const { data: overview } = useQuery({
    queryKey: ["prometheus-integration"],
    queryFn: fetchPrometheusIntegration,
  });

  const { data: deliveriesData } = useQuery({
    queryKey: ["prometheus-deliveries"],
    queryFn: () => fetchPrometheusDeliveries(25),
  });

  function invalidateAll() {
    void queryClient.invalidateQueries({ queryKey: ["prometheus-integration"] });
    void queryClient.invalidateQueries({ queryKey: ["prometheus-deliveries"] });
    void queryClient.invalidateQueries({ queryKey: ["integrations-status"] });
    void queryClient.invalidateQueries({ queryKey: ["api-keys"] });
  }

  const toggleConfigMut = useMutation({
    mutationFn: (nextEnabled: boolean) => updatePrometheusConfig(nextEnabled),
    onSuccess: () => {
      setPortalError(null);
      invalidateAll();
    },
    onError: (err: Error) => setPortalError(err.message),
  });

  const createCredMut = useMutation({
    mutationFn: async (): Promise<IntegrationCredentialCreated> => {
      const label = credName.trim() || "Prometheus Alertmanager";
      if (overview) {
        return createPrometheusCredential({
          name: label,
          enable_hmac: enableHmac,
        });
      }
      const created = await createApiKey({
        name: label,
        enable_hmac: enableHmac,
      });
      return {
        ...created,
        masked_key: `${created.key_prefix}***`,
        rotated_from_id: null,
        revoked_at: null,
        warning: "Save this credential now. Complete secrets are never shown again.",
      };
    },
    onSuccess: (created) => {
      setPortalError(null);
      setCreatedCred(created);
      setSimulatorApiKey(created.plaintext_key);
      setCredName("Prometheus Alertmanager");
      setEnableHmac(false);
      invalidateAll();
    },
    onError: (err: Error) => setPortalError(err.message),
  });

  const toggleCredMut = useMutation({
    mutationFn: ({ id, isActive }: { id: string; isActive: boolean }) =>
      togglePrometheusCredential(id, isActive),
    onSuccess: () => {
      setPortalError(null);
      invalidateAll();
    },
    onError: (err: Error) => setPortalError(err.message),
  });

  const rotateCredMut = useMutation({
    mutationFn: (id: string) =>
      rotatePrometheusCredential(id, { revoke_old_immediately: true }),
    onSuccess: (created) => {
      setPortalError(null);
      setCreatedCred(created);
      setConfirmRevokeId(null);
      invalidateAll();
    },
    onError: (err: Error) => setPortalError(err.message),
  });

  const revokeCredMut = useMutation({
    mutationFn: (id: string) => revokePrometheusCredential(id),
    onSuccess: () => {
      setPortalError(null);
      setConfirmRevokeId(null);
      invalidateAll();
    },
    onError: (err: Error) => setPortalError(err.message),
  });

  const verifyMut = useMutation({
    mutationFn: () => testPrometheusConnection({ mode: "verify" }),
    onSuccess: (result) => {
      setPortalError(null);
      setVerifyResult(result);
      invalidateAll();
    },
    onError: (err: Error) => setPortalError(err.message),
  });

  async function handleCopy(key: string, value: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedField(key);
      window.setTimeout(() => {
        setCopiedField((prev) => (prev === key ? null : prev));
      }, 2000);
    } catch {
      // Clipboard API unavailable in headless test runner
    }
  }

  const orgSlug =
    overview?.organization_slug ?? effectiveStatus?.organization_slug ?? organization?.slug ?? "";
  const orgName = overview?.organization_name ?? organization?.name ?? "Organization Workspace";
  const isEnabled = overview?.is_enabled ?? effectiveStatus?.is_enabled ?? true;
  const statusValue: PrometheusStatus["status"] =
    overview?.status ?? effectiveStatus?.status ?? "unconfigured";
  const statusBadge = PORTAL_STATUS_STYLES[statusValue] ?? PORTAL_STATUS_STYLES.unconfigured;

  const activeKeysCount =
    overview?.active_credentials_count ?? effectiveStatus?.active_api_keys ?? 0;
  const ingestedAlerts = overview?.ingested_alerts ?? effectiveStatus?.ingested_alerts ?? 0;
  const firingAlerts = overview?.firing_alerts ?? effectiveStatus?.firing_alerts ?? 0;
  const totalOccurrences =
    overview?.total_alert_occurrences ?? effectiveStatus?.total_alert_occurrences ?? ingestedAlerts;
  const duplicateSuppressed =
    overview?.duplicate_alerts_suppressed ??
    effectiveStatus?.duplicate_alerts_suppressed ??
    Math.max(0, totalOccurrences - ingestedAlerts);
  const openIncidents = overview?.open_incidents ?? effectiveStatus?.open_incidents ?? 0;
  const lastDeliveryAt = overview?.last_delivery_at ?? effectiveStatus?.last_received_at ?? null;
  const lastErrorAt = overview?.last_error_at ?? effectiveStatus?.last_error_at ?? null;
  const lastErrorMessage =
    overview?.last_error_message ?? effectiveStatus?.last_error_message ?? null;

  const origin = typeof window !== "undefined" ? window.location.origin : "http://localhost:5173";
  const relativeWebhook = orgSlug
    ? `/api/v1/webhooks/prometheus/${orgSlug}`
    : effectiveStatus?.webhook_endpoint || "/api/v1/alerts/webhook";
  const displayWebhookUrl =
    overview?.webhook_url && overview.webhook_url.startsWith("http")
      ? overview.webhook_url
      : `${origin}${relativeWebhook}`;
  const liveProbeEndpoint = orgSlug
    ? `${API_BASE_URL}/webhooks/prometheus/${orgSlug}`
    : `${API_BASE_URL}/alerts/webhook`;
  const metricsEndpoint =
    overview?.metrics_endpoint ?? effectiveStatus?.metrics_endpoint ?? "/metrics";
  const mappingRows = overview?.payload_mapping ?? effectiveStatus?.payload_mapping ?? [];
  const credentials = overview?.credentials ?? [];
  const deliveries = deliveriesData?.items ?? [];

  const alertmanagerYaml = buildAlertmanagerConfig(displayWebhookUrl, orgSlug);

  async function runPrometheusProbe() {
    setProbeBusy(true);
    setProbeResult(null);
    const now = new Date().toISOString();
    const payload = {
      version: "4",
      groupKey: `probe-${orgSlug || "default"}-${probeService}`,
      status: probeStatus,
      receiver: orgSlug ? `intellitriage-${orgSlug}` : "intellitriage-webhook",
      groupLabels: { alertname: "PrometheusProbeHighLatency", service: probeService },
      commonLabels: {
        alertname: "PrometheusProbeHighLatency",
        service: probeService,
        env: "staging",
        cluster: "eu-west-1",
        severity: "warning",
      },
      commonAnnotations: {
        summary: `Prometheus webhook probe (${probeStatus}) for ${probeService}`,
        description: "End-to-end Alertmanager v4 probe dispatched from Integrations portal.",
      },
      alerts: [
        {
          status: probeStatus,
          labels: {
            alertname: "PrometheusProbeHighLatency",
            service: probeService,
            env: "staging",
            cluster: "eu-west-1",
            instance: `${probeService}-probe-01:8080`,
            severity: "warning",
          },
          annotations: {
            summary: `Prometheus webhook probe (${probeStatus}) for ${probeService}`,
            description: "Triggered via Organization Integration Portal.",
          },
          startsAt: now,
          endsAt: probeStatus === "resolved" ? now : "0001-01-01T00:00:00Z",
          fingerprint: `probe_${probeService}_01`,
        },
      ],
    };

    try {
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
        "X-Alert-Source": "prometheus",
      };
      if (simulatorApiKey.trim()) {
        headers.Authorization = `Bearer ${simulatorApiKey.trim()}`;
      }
      const res = await fetch(liveProbeEndpoint, {
        method: "POST",
        headers,
        body: JSON.stringify(payload),
      });
      const body = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }));
      setProbeResult({ status: res.status, body });
      invalidateAll();
    } catch (err) {
      setProbeResult({
        status: 0,
        body: { error: err instanceof Error ? err.message : "Network failure" },
      });
    } finally {
      setProbeBusy(false);
    }
  }

  return (
    <div className="space-y-5 text-xs">
      {/* Organization Portal Status Banner */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-3">
          <div>
            <div className="text-[11px] uppercase tracking-wide text-slate-400">
              Organization Prometheus Integration
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-2">
              <span className="text-sm font-semibold text-white">{orgName}</span>
              {orgSlug ? (
                <span className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 font-mono text-[10px] text-cyan-300">
                  {orgSlug}
                </span>
              ) : null}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {canOperate ? (
              <button
                type="button"
                disabled={verifyMut.isPending}
                onClick={() => verifyMut.mutate()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-3 py-1.5 font-semibold text-cyan-200 hover:bg-cyan-500/20 disabled:opacity-50"
              >
                <Activity className="h-3.5 w-3.5" />
                {verifyMut.isPending ? "Verifying..." : "Verify Connection"}
              </button>
            ) : null}
            {isOrgAdmin ? (
              <button
                type="button"
                disabled={toggleConfigMut.isPending}
                onClick={() => toggleConfigMut.mutate(!isEnabled)}
                data-testid="prometheus-enable-toggle"
                className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 font-semibold disabled:opacity-50 ${
                  isEnabled
                    ? "border-rose-500/40 bg-rose-500/15 text-rose-200 hover:bg-rose-500/25"
                    : "border-emerald-500/40 bg-emerald-500/15 text-emerald-200 hover:bg-emerald-500/25"
                }`}
              >
                <Power className="h-3.5 w-3.5" />
                {isEnabled ? "Disable Integration" : "Enable Integration"}
              </button>
            ) : null}
          </div>
        </div>

        <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div>
            <div className="text-[11px] uppercase text-slate-400">Connection Status</div>
            <div className="mt-1.5 flex items-center gap-2">
              {isLoading && !overview && !effectiveStatus ? (
                <span className="text-slate-400">Loading...</span>
              ) : (
                <span
                  data-testid="prometheus-connection-status"
                  className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 font-semibold ${statusBadge.className}`}
                >
                  {statusValue === "disabled" ? (
                    <XCircle className="h-3.5 w-3.5" />
                  ) : statusValue === "unconfigured" ? (
                    <AlertTriangle className="h-3.5 w-3.5" />
                  ) : (
                    <CheckCircle2 className="h-3.5 w-3.5" />
                  )}
                  {statusBadge.label}
                </span>
              )}
            </div>
          </div>

          <div>
            <div className="text-[11px] uppercase text-slate-400">Active Credentials</div>
            <div className="mt-1 font-mono text-lg font-bold text-white">{activeKeysCount}</div>
          </div>

          <div>
            <div className="text-[11px] uppercase text-slate-400">Ingested Alerts</div>
            <div className="mt-1 font-mono text-lg font-bold text-white">{ingestedAlerts}</div>
          </div>

          <div>
            <div className="text-[11px] uppercase text-slate-400">Last Webhook Delivery</div>
            <div className="mt-1 font-mono text-xs text-slate-200">
              {lastDeliveryAt ? new Date(lastDeliveryAt).toLocaleString() : "Never"}
            </div>
          </div>
        </div>

        <div
          data-testid="prometheus-workspace-counts"
          className="mt-4 grid grid-cols-2 gap-3 rounded-lg border border-slate-800/80 bg-slate-950/60 p-3 sm:grid-cols-4"
        >
          <div>
            <div className="text-[10px] uppercase text-slate-400">Active Firing Alerts</div>
            <div className="mt-0.5 font-mono text-sm font-semibold text-amber-300">
              {firingAlerts}
            </div>
          </div>
          <div>
            <div className="text-[10px] uppercase text-slate-400">Total Alert Occurrences</div>
            <div className="mt-0.5 font-mono text-sm font-semibold text-white">
              {totalOccurrences}
            </div>
          </div>
          <div>
            <div className="text-[10px] uppercase text-slate-400">Duplicates Suppressed</div>
            <div className="mt-0.5 font-mono text-sm font-semibold text-cyan-300">
              {duplicateSuppressed}
            </div>
          </div>
          <div>
            <div className="text-[10px] uppercase text-slate-400">Workspace Open Incidents</div>
            <div className="mt-0.5 font-mono text-sm font-semibold text-rose-300">
              {openIncidents}
            </div>
          </div>
        </div>

        {lastErrorMessage ? (
          <div
            data-testid="prometheus-last-error"
            className="mt-4 flex flex-wrap items-start justify-between gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-rose-200"
          >
            <div className="flex items-start gap-2">
              <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
              <div>
                <div className="font-semibold">Last Delivery Error</div>
                <div className="text-[11px] text-rose-100">{lastErrorMessage}</div>
              </div>
            </div>
            {lastErrorAt ? (
              <span className="font-mono text-[10px] text-rose-300">
                {new Date(lastErrorAt).toLocaleString()}
              </span>
            ) : null}
          </div>
        ) : null}

        {portalError ? (
          <div className="mt-3 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-rose-200">
            {portalError}
          </div>
        ) : null}
      </div>

      {/* Safe Connection Test Summary */}
      {verifyResult ? (
        <div
          data-testid="prometheus-verify-result"
          className={`rounded-xl border p-4 ${
            verifyResult.ok
              ? "border-emerald-500/40 bg-emerald-950/20"
              : "border-amber-500/40 bg-amber-950/20"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 font-semibold text-white">
              <ShieldCheck
                className={`h-4 w-4 ${verifyResult.ok ? "text-emerald-400" : "text-amber-400"}`}
              />
              {verifyResult.ok
                ? "Prometheus Integration Verified Ready"
                : "Prometheus Verification Requires Attention"}
            </div>
            <span className="font-mono text-[10px] text-slate-400">
              {new Date(verifyResult.tested_at).toLocaleString()}
            </span>
          </div>
          <div className="mt-3 grid grid-cols-1 gap-2 md:grid-cols-2">
            {verifyResult.checks.map((step) => (
              <div
                key={step.name}
                className="flex items-start gap-2 rounded-lg border border-slate-800 bg-slate-950/60 p-2.5"
              >
                {step.passed ? (
                  <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
                ) : (
                  <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-400" />
                )}
                <div>
                  <div className="font-medium text-white">{step.name}</div>
                  <div className="text-[11px] text-slate-400">{step.detail}</div>
                </div>
              </div>
            ))}
          </div>
        </div>
      ) : null}

      {/* Organization-Specific Webhook Endpoint & Alertmanager Config */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <h3 className="text-sm font-semibold text-white">Organization Webhook Endpoint</h3>
          <p className="mt-1 text-slate-400">
            Configure Alertmanager to POST v4 payloads to your organization-scoped webhook URL with{" "}
            <code className="text-cyan-300">Authorization: Bearer &lt;credential&gt;</code>.
          </p>

          <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950 p-3">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[11px] uppercase text-slate-400">
                Primary Alertmanager Webhook URL
              </span>
              <CopyButton
                fieldKey="webhook-url"
                copiedField={copiedField}
                value={displayWebhookUrl}
                label="Copy URL"
                onCopy={handleCopy}
              />
            </div>
            <div
              data-testid="prometheus-org-webhook-url"
              className="mt-1.5 break-all font-mono text-[11px] font-semibold text-cyan-300"
            >
              {displayWebhookUrl}
            </div>
          </div>

          <div className="mt-3 space-y-1.5 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-[11px] text-slate-300">
            <div>
              <span className="font-semibold text-slate-200">Method:</span>{" "}
              <code className="text-emerald-300">POST</code>
            </div>
            <div>
              <span className="font-semibold text-slate-200">Legacy Shared Endpoint:</span>{" "}
              <code className="text-slate-300">{overview?.legacy_webhook_url ?? "/api/v1/alerts/webhook"}</code>{" "}
              (routes strictly by credential organization)
            </div>
            <div>
              <span className="font-semibold text-slate-200">Prometheus Scrape Path:</span>{" "}
              <code className="text-emerald-300">{metricsEndpoint}</code>
            </div>
            <div>
              <span className="font-semibold text-slate-200">Cross-Tenant Protection:</span> Credentials
              issued for another organization or sent while disabled are rejected with{" "}
              <code className="text-rose-300">HTTP 403</code>.
            </div>
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <div className="flex items-center justify-between gap-2">
            <h3 className="flex items-center gap-2 text-sm font-semibold text-white">
              <Terminal className="h-4 w-4 text-cyan-400" /> Alertmanager Configuration Example
            </h3>
            <CopyButton
              fieldKey="alertmanager-yaml"
              copiedField={copiedField}
              value={alertmanagerYaml}
              label="Copy YAML"
              onCopy={handleCopy}
            />
          </div>
          <pre
            data-testid="prometheus-alertmanager-yaml"
            className="mt-3 overflow-x-auto rounded-lg border border-slate-800 bg-slate-950 p-3 font-mono text-[11px] text-slate-200"
          >
            {alertmanagerYaml}
          </pre>
        </div>
      </div>

      {/* Organization-Scoped Webhook Credentials */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-semibold text-white">
              <Key className="h-4 w-4 text-amber-400" /> Prometheus Webhook Credentials
            </h3>
            <p className="mt-0.5 text-slate-400">
              Credentials are cryptographically hashed server-side and displayed only once when generated or rotated.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {onSwitchToKeysTab ? (
              <button
                type="button"
                onClick={onSwitchToKeysTab}
                className="rounded border border-slate-700 bg-slate-800 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-700"
              >
                Manage All Keys
              </button>
            ) : null}
            {!isOrgAdmin ? (
              <span className="rounded border border-slate-700 bg-slate-800 px-2.5 py-1 text-[11px] text-slate-300">
                Org Admin required to create, rotate, or revoke credentials
              </span>
            ) : null}
          </div>
        </div>

        {isOrgAdmin ? (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              createCredMut.mutate();
            }}
            className="mt-4 flex flex-wrap items-end gap-3 rounded-lg border border-slate-800 bg-slate-950/60 p-3"
          >
            <div className="min-w-[220px] flex-1">
              <label htmlFor="prom-cred-name" className="block text-[11px] text-slate-400">
                Credential Label
              </label>
              <input
                id="prom-cred-name"
                value={credName}
                onChange={(e) => setCredName(e.target.value)}
                required
                placeholder="Production Alertmanager Cluster"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
              />
            </div>
            <label className="inline-flex items-center gap-2 pb-1.5 text-slate-300">
              <input
                type="checkbox"
                checked={enableHmac}
                onChange={(e) => setEnableHmac(e.target.checked)}
                className="rounded border-slate-700"
              />
              Enable HMAC SHA-256 signing
            </label>
            <button
              type="submit"
              disabled={createCredMut.isPending}
              data-testid="generate-prom-credential-btn"
              className="rounded-lg bg-cyan-500 px-4 py-1.5 font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
            >
              {createCredMut.isPending ? "Generating..." : "Generate Key"}
            </button>
          </form>
        ) : null}

        {createdCred ? (
          <div
            data-testid="copy-once-credential-banner"
            className="mt-4 space-y-2.5 rounded-lg border border-amber-500/40 bg-amber-500/10 p-4 text-xs"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="font-semibold text-amber-300">
                Copy-Once Credential Issued — Save Now
              </div>
              <button
                type="button"
                onClick={() => setCreatedCred(null)}
                className="rounded border border-amber-500/40 px-2 py-0.5 text-[11px] text-amber-200 hover:bg-amber-500/20"
              >
                Dismiss
              </button>
            </div>
            <p className="text-[11px] text-amber-100">{createdCred.warning}</p>
            <div className="flex flex-wrap items-center justify-between gap-2 rounded bg-slate-950 px-3 py-2">
              <span
                data-testid="copy-once-plaintext-key"
                className="break-all font-mono text-[11px] text-emerald-300"
              >
                Bearer {createdCred.plaintext_key}
              </span>
              <div className="flex items-center gap-2">
                <CopyButton
                  fieldKey="plaintext-key"
                  copiedField={copiedField}
                  value={createdCred.plaintext_key}
                  label="Copy Key"
                  onCopy={handleCopy}
                />
                <button
                  type="button"
                  onClick={() => setSimulatorApiKey(createdCred.plaintext_key)}
                  className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-1 text-[11px] font-medium text-emerald-200 hover:bg-emerald-500/25"
                >
                  Use in Probe
                </button>
              </div>
            </div>
            {createdCred.hmac_secret ? (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded bg-slate-950 px-3 py-2">
                <span className="break-all font-mono text-[11px] text-cyan-300">
                  HMAC Secret: {createdCred.hmac_secret}
                </span>
                <CopyButton
                  fieldKey="hmac-secret"
                  copiedField={copiedField}
                  value={createdCred.hmac_secret}
                  label="Copy HMAC"
                  onCopy={handleCopy}
                />
              </div>
            ) : null}
          </div>
        ) : null}

        <div className="mt-4 overflow-x-auto">
          <table className="w-full text-left">
            <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
              <tr>
                <th className="py-2 pr-3">Name</th>
                <th className="py-2 pr-3">Masked Key</th>
                <th className="py-2 pr-3">Security</th>
                <th className="py-2 pr-3">Status</th>
                <th className="py-2 pr-3">Last Used</th>
                {isOrgAdmin ? <th className="py-2 text-right">Actions</th> : null}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/80">
              {credentials.length === 0 ? (
                <tr>
                  <td colSpan={isOrgAdmin ? 6 : 5} className="py-4 text-center text-slate-400">
                    No Prometheus credentials issued for this organization yet.
                  </td>
                </tr>
              ) : (
                credentials.map((cred) => {
                  const isRevoked = Boolean(cred.revoked_at);
                  return (
                    <tr key={cred.id} data-testid={`prom-cred-row-${cred.id}`}>
                      <td className="py-2.5 pr-3">
                        <div className="font-medium text-white">{cred.name}</div>
                        {cred.rotated_from_id ? (
                          <div className="text-[10px] text-cyan-300">Rotated replacement</div>
                        ) : null}
                      </td>
                      <td className="py-2.5 pr-3 font-mono text-slate-300">{cred.masked_key}</td>
                      <td className="py-2.5 pr-3">
                        <span className="rounded border border-slate-700 bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-200">
                          {cred.has_hmac ? "Bearer + HMAC" : "Bearer Token"}
                        </span>
                      </td>
                      <td className="py-2.5 pr-3">
                        {isRevoked ? (
                          <span className="rounded bg-rose-500/20 px-2 py-0.5 text-[10px] font-semibold text-rose-300">
                            Revoked
                          </span>
                        ) : cred.is_active ? (
                          <span className="rounded bg-emerald-500/20 px-2 py-0.5 text-[10px] font-semibold text-emerald-300">
                            Active
                          </span>
                        ) : (
                          <span className="rounded bg-amber-500/20 px-2 py-0.5 text-[10px] font-semibold text-amber-300">
                            Disabled
                          </span>
                        )}
                      </td>
                      <td className="py-2.5 pr-3 font-mono text-[11px] text-slate-400">
                        {cred.last_used_at ? new Date(cred.last_used_at).toLocaleString() : "Never"}
                      </td>
                      {isOrgAdmin ? (
                        <td className="py-2.5 text-right">
                          {!isRevoked ? (
                            <div className="inline-flex flex-wrap items-center justify-end gap-1.5">
                              <button
                                type="button"
                                disabled={toggleCredMut.isPending}
                                onClick={() =>
                                  toggleCredMut.mutate({ id: cred.id, isActive: !cred.is_active })
                                }
                                className="rounded border border-slate-700 bg-slate-800 px-2 py-1 text-[11px] text-slate-200 hover:bg-slate-700"
                              >
                                {cred.is_active ? "Disable" : "Enable"}
                              </button>
                              <button
                                type="button"
                                disabled={rotateCredMut.isPending}
                                onClick={() => rotateCredMut.mutate(cred.id)}
                                className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/10 px-2 py-1 text-[11px] text-cyan-200 hover:bg-cyan-500/20"
                              >
                                <RefreshCw className="h-3 w-3" /> Rotate
                              </button>
                              {confirmRevokeId === cred.id ? (
                                <>
                                  <button
                                    type="button"
                                    disabled={revokeCredMut.isPending}
                                    onClick={() => revokeCredMut.mutate(cred.id)}
                                    className="rounded bg-rose-600 px-2 py-1 text-[11px] font-semibold text-white hover:bg-rose-500"
                                  >
                                    Confirm Revoke
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => setConfirmRevokeId(null)}
                                    className="rounded border border-slate-700 px-2 py-1 text-[11px] text-slate-300"
                                  >
                                    Cancel
                                  </button>
                                </>
                              ) : (
                                <button
                                  type="button"
                                  onClick={() => setConfirmRevokeId(cred.id)}
                                  className="inline-flex items-center gap-1 rounded border border-rose-500/40 bg-rose-500/10 px-2 py-1 text-[11px] text-rose-300 hover:bg-rose-500/20"
                                >
                                  <Trash2 className="h-3 w-3" /> Revoke
                                </button>
                              )}
                            </div>
                          ) : (
                            <span className="text-[11px] text-slate-500">Permanently revoked</span>
                          )}
                        </td>
                      ) : null}
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Live Webhook Probe & Payload Mapping */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <h3 className="flex items-center gap-2 text-sm font-semibold text-white">
            <Send className="h-4 w-4 text-emerald-400" /> Live Prometheus Webhook Probe
          </h3>
          <p className="mt-1 text-slate-400">
            Dispatches a real signed/authenticated Alertmanager v4 payload to{" "}
            <code className="text-cyan-300">{liveProbeEndpoint}</code>.
          </p>

          <div className="mt-3 space-y-3">
            <div>
              <label htmlFor="prom-probe-key" className="block text-[11px] text-slate-400">
                Bearer Credential (held in memory only)
              </label>
              <input
                id="prom-probe-key"
                type="password"
                value={simulatorApiKey}
                onChange={(e) => setSimulatorApiKey(e.target.value)}
                placeholder="Paste Prometheus Bearer API key (it_live_...)"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100"
              />
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label htmlFor="prom-probe-service" className="block text-[11px] text-slate-400">
                  Target Service
                </label>
                <input
                  id="prom-probe-service"
                  value={probeService}
                  onChange={(e) => setProbeService(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
                />
              </div>
              <div>
                <label htmlFor="prom-probe-status" className="block text-[11px] text-slate-400">
                  Prometheus probe status
                </label>
                <select
                  id="prom-probe-status"
                  value={probeStatus}
                  onChange={(e) => setProbeStatus(e.target.value as "firing" | "resolved")}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
                >
                  <option value="firing">firing</option>
                  <option value="resolved">resolved</option>
                </select>
              </div>
            </div>

            {canOperate ? (
              <button
                type="button"
                disabled={probeBusy}
                onClick={runPrometheusProbe}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3.5 py-1.5 font-semibold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
              >
                <Send className="h-3.5 w-3.5" />
                {probeBusy ? "Sending..." : "Test Prometheus Webhook"}
              </button>
            ) : (
              <span className="inline-block text-[11px] text-slate-400">
                Viewers cannot dispatch live webhook probes.
              </span>
            )}

            {probeResult ? (
              <div
                data-testid="prometheus-probe-result"
                className={`rounded-lg border p-3 ${
                  probeResult.status >= 200 && probeResult.status < 300
                    ? "border-slate-800 bg-slate-950"
                    : "border-rose-500/40 bg-rose-950/20"
                }`}
              >
                <div className="font-mono text-[11px] font-semibold text-white">
                  HTTP {probeResult.status}
                </div>
                {extractProbeErrorMessage(probeResult.body, probeResult.status) ? (
                  <div
                    data-testid="prometheus-probe-error"
                    className="mt-1 text-[11px] text-rose-200"
                  >
                    {extractProbeErrorMessage(probeResult.body, probeResult.status)}
                  </div>
                ) : null}
                <pre className="mt-1 overflow-x-auto font-mono text-[11px] text-slate-300">
                  {JSON.stringify(probeResult.body, null, 2)}
                </pre>
              </div>
            ) : null}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <h3 className="text-sm font-semibold text-white">
            Payload Field Normalization (Alertmanager v4)
          </h3>
          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-left">
              <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
                <tr>
                  <th className="py-2 pr-3">Prometheus Field</th>
                  <th className="py-2 pr-3">IntelliTriage Field</th>
                  <th className="py-2">Purpose</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/80">
                {mappingRows.length === 0 ? (
                  <tr>
                    <td colSpan={3} className="py-3 text-slate-400">
                      Loading payload schema mapping...
                    </td>
                  </tr>
                ) : (
                  mappingRows.map((row) => (
                    <tr key={row.prometheus_field}>
                      <td className="py-2 pr-3 font-mono text-cyan-300">{row.prometheus_field}</td>
                      <td className="py-2 pr-3 font-mono text-emerald-300">
                        {row.intellitriage_field}
                      </td>
                      <td className="py-2 text-slate-300">{row.purpose}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      {/* Organization Delivery Telemetry History */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-white">Recent Delivery History</h3>
            <p className="mt-0.5 text-slate-400">
              Scoped exclusively to {orgName} ({deliveriesData?.total ?? deliveries.length} recorded
              deliveries, {deliveriesData?.failed_count ?? 0} failed/rejected).
            </p>
          </div>
        </div>

        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-left">
            <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
              <tr>
                <th className="py-2 pr-3">Timestamp</th>
                <th className="py-2 pr-3">Result</th>
                <th className="py-2 pr-3">HTTP</th>
                <th className="py-2 pr-3">Key Prefix</th>
                <th className="py-2 pr-3">Alerts / Incidents</th>
                <th className="py-2">Endpoint &amp; Detail</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/80">
              {deliveries.length === 0 ? (
                <tr>
                  <td colSpan={6} className="py-4 text-center text-slate-400">
                    No webhook delivery events recorded yet for this organization.
                  </td>
                </tr>
              ) : (
                deliveries.map((item) => (
                  <tr key={item.id}>
                    <td className="py-2 pr-3 font-mono text-[11px] text-slate-300">
                      {new Date(item.created_at).toLocaleString()}
                    </td>
                    <td className="py-2 pr-3">
                      <span
                        className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                          DELIVERY_STATUS_STYLES[item.status]
                        }`}
                      >
                        {item.status}
                        {item.is_test ? " (test)" : ""}
                        {item.idempotent_replay ? " (replay)" : ""}
                      </span>
                    </td>
                    <td className="py-2 pr-3 font-mono text-slate-200">{item.http_status}</td>
                    <td className="py-2 pr-3 font-mono text-slate-300">
                      {item.key_prefix ?? "—"}
                    </td>
                    <td className="py-2 pr-3 font-mono text-slate-200">
                      {item.alert_count} / +{item.created_incidents} inc ({item.deduplicated_alerts} dedup)
                    </td>
                    <td className="py-2 text-slate-300">
                      <div className="font-mono text-[11px]">{item.endpoint}</div>
                      {item.error_message ? (
                        <div className="text-[11px] text-rose-300">{item.error_message}</div>
                      ) : null}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
