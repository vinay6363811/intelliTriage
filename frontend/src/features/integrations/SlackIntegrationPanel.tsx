import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  History,
  MessageSquare,
  Send,
  ShieldCheck,
  Sparkles,
} from "lucide-react";

import {
  disableSlackConfig,
  fetchSlackDeliveries,
  simulateSlackNotification,
  testSlackIntegration,
  updateSlackConfig,
} from "../../api/operations";
import {
  canOperateIntegrations,
  isOrgAdminUser,
  useAuthStore,
} from "../../stores/authStore";
import type {
  IncidentSeverity,
  SlackEventPreferences,
  SlackSimulationResponse,
  SlackStatus,
} from "../../types/api";

interface Props {
  slackData?: SlackStatus;
  isLoading: boolean;
}

const DEFAULT_EVENT_PREFS: SlackEventPreferences = {
  created: true,
  escalated: true,
  acknowledged: true,
  resolved: true,
};

export function SlackIntegrationPanel({ slackData, isLoading }: Props) {
  const queryClient = useQueryClient();
  const user = useAuthStore((s) => s.user);
  const organization = useAuthStore((s) => s.organization);
  const isAdmin = isOrgAdminUser(user, organization);
  const canOperate = canOperateIntegrations(user, organization);

  // Admin webhook configuration state
  const [webhookUrl, setWebhookUrl] = useState("");
  const [channelName, setChannelName] = useState(slackData?.channel_name ?? "#incidents");
  const [minSeverity, setMinSeverity] = useState<IncidentSeverity>(
    slackData?.min_severity ?? "P2",
  );
  const [isEnabled, setIsEnabled] = useState<boolean>(slackData?.is_enabled ?? true);
  const [eventPrefs, setEventPrefs] = useState<SlackEventPreferences>(
    slackData?.event_preferences ?? DEFAULT_EVENT_PREFS,
  );

  // Simulator / test controls
  const [simSeverity, setSimSeverity] = useState<IncidentSeverity>("P1");
  const [simTitle, setSimTitle] = useState("Checkout 5xx Error Spike > 5%");
  const [simServices, setSimServices] = useState("checkout-api, postgres-primary");
  const [simAlertCount, setSimAlertCount] = useState(6);
  const [simIncidentId, setSimIncidentId] = useState("");
  const [simOutput, setSimOutput] = useState<SlackSimulationResponse | null>(null);

  const { data: deliveriesData } = useQuery({
    queryKey: ["slack-deliveries"],
    queryFn: fetchSlackDeliveries,
  });

  useEffect(() => {
    if (slackData) {
      setChannelName(slackData.channel_name);
      setMinSeverity(slackData.min_severity);
      setIsEnabled(slackData.is_enabled);
      if (slackData.event_preferences) {
        setEventPrefs(slackData.event_preferences);
      }
    }
  }, [slackData]);

  const saveMut = useMutation({
    mutationFn: updateSlackConfig,
    onSuccess: () => {
      setWebhookUrl("");
      void queryClient.invalidateQueries({ queryKey: ["integrations-status"] });
      void queryClient.invalidateQueries({ queryKey: ["slack-deliveries"] });
    },
  });

  const disableMut = useMutation({
    mutationFn: disableSlackConfig,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["integrations-status"] });
      void queryClient.invalidateQueries({ queryKey: ["slack-deliveries"] });
    },
  });

  const simMut = useMutation({
    mutationFn: (mode: "simulate" | "test") => {
      const payload = {
        incident_id: simIncidentId.trim() || null,
        severity: simSeverity,
        title: simTitle,
        services: simServices
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean),
        alert_count: Math.max(1, Number(simAlertCount) || 1),
      };
      return mode === "simulate"
        ? simulateSlackNotification(payload)
        : testSlackIntegration(payload);
    },
    onSuccess: (res) => {
      setSimOutput(res);
      void queryClient.invalidateQueries({ queryKey: ["integrations-status"] });
      void queryClient.invalidateQueries({ queryKey: ["slack-deliveries"] });
    },
  });

  const configured = Boolean(slackData?.configured);

  return (
    <div className="space-y-5 text-xs">
      {/* Live Slack Telemetry Banner */}
      <div className="grid grid-cols-1 gap-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 md:grid-cols-4">
        <div>
          <div className="text-[11px] uppercase text-slate-400">Slack Integration</div>
          <div className="mt-1.5">
            {isLoading ? (
              <span className="text-slate-400">Loading...</span>
            ) : configured && slackData?.is_enabled ? (
              <span
                data-testid="slack-status-badge"
                className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-0.5 font-semibold text-emerald-300"
              >
                <CheckCircle2 className="h-3.5 w-3.5" /> Connected ({slackData.source})
              </span>
            ) : (
              <span
                data-testid="slack-status-badge"
                className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/40 bg-amber-500/15 px-2.5 py-0.5 font-semibold text-amber-300"
              >
                <AlertTriangle className="h-3.5 w-3.5" /> Credentials Missing / Simulated Mode
              </span>
            )}
          </div>
        </div>
        <div>
          <div className="text-[11px] uppercase text-slate-400">Target Channel &amp; Threshold</div>
          <div className="mt-1 font-mono text-sm font-semibold text-white">
            {slackData?.channel_name ?? "#incidents"} ({slackData?.min_severity ?? "P2"}+)
          </div>
          {slackData?.masked_webhook_url ? (
            <div className="mt-0.5 font-mono text-[10px] text-slate-400">
              Destination: {slackData.masked_webhook_url}
            </div>
          ) : null}
        </div>
        <div>
          <div className="text-[11px] uppercase text-slate-400">Live Slack Deliveries</div>
          <div className="mt-1 text-lg font-bold text-cyan-300">{slackData?.total_sent ?? 0}</div>
        </div>
        <div>
          <div className="text-[11px] uppercase text-slate-400">Duplicate Suppression</div>
          <div className="mt-1 flex items-center gap-1.5 text-emerald-300">
            <ShieldCheck className="h-4 w-4 shrink-0" />
            <span>Guarded via notification_logs.dedup_tag</span>
          </div>
        </div>
      </div>

      {/* Missing Credentials Configuration Guide */}
      {!configured ? (
        <div
          data-testid="slack-config-guide"
          className="space-y-2 rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-amber-100"
        >
          <div className="font-semibold text-amber-200">
            Slack Webhook Credentials Not Configured — Setup Guide
          </div>
          <ol className="list-inside list-decimal space-y-1 text-[11px] text-amber-100/90">
            <li>
              In your Slack workspace, create a Slack App and enable{" "}
              <strong>Incoming Webhooks</strong> for your incident channel (e.g.{" "}
              <code>#incidents</code>).
            </li>
            <li>
              Copy the generated URL (<code>https://hooks.slack.com/services/...</code>) and paste
              it below (stored Fernet-encrypted in PostgreSQL), OR set{" "}
              <code>SLACK_WEBHOOK_URL</code> in backend <code>.env</code>.
            </li>
            <li>
              Until credentials are provided, live Slack notifications stay inactive and you can verify
              formatting safely using the <strong>Slack Notification Simulator</strong> below.
            </li>
          </ol>
        </div>
      ) : null}

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-12">
        {/* Configuration Form */}
        <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 xl:col-span-5">
          <div className="flex items-center gap-2 text-sm font-semibold text-white">
            <MessageSquare className="h-4 w-4 text-cyan-400" />
            Slack Webhook Configuration
          </div>

          {!isAdmin ? (
            <div className="rounded-lg border border-slate-800 bg-slate-950 p-3 text-slate-400">
              Slack webhook credentials are managed by users with the{" "}
              <code className="text-cyan-300">admin</code> role.
            </div>
          ) : (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                saveMut.mutate({
                  webhook_url: webhookUrl.trim() || null,
                  channel_name: channelName,
                  min_severity: minSeverity,
                  is_enabled: isEnabled,
                  event_preferences: eventPrefs,
                });
              }}
              className="space-y-3"
            >
              <div>
                <label htmlFor="slack-webhook-url" className="mb-1 block text-slate-400">
                  Incoming Webhook URL {configured ? "(leave blank to keep stored URL)" : ""}
                </label>
                <input
                  id="slack-webhook-url"
                  type="password"
                  value={webhookUrl}
                  onChange={(e) => setWebhookUrl(e.target.value)}
                  placeholder="https://hooks.slack.com/services/T000/B000/XXXX"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
                />
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label htmlFor="slack-channel" className="mb-1 block text-slate-400">
                    Channel Name
                  </label>
                  <input
                    id="slack-channel"
                    required
                    value={channelName}
                    onChange={(e) => setChannelName(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                  />
                </div>
                <div>
                  <label htmlFor="slack-min-sev" className="mb-1 block text-slate-400">
                    Minimum Severity
                  </label>
                  <select
                    id="slack-min-sev"
                    value={minSeverity}
                    onChange={(e) => setMinSeverity(e.target.value as IncidentSeverity)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
                  >
                    <option value="P1">P1 (Critical only)</option>
                    <option value="P2">P2 (High &amp; Critical)</option>
                    <option value="P3">P3 (Warning+)</option>
                    <option value="P4">P4 (All Incidents)</option>
                  </select>
                </div>
              </div>

              <label className="flex items-center gap-2 text-slate-300">
                <input
                  type="checkbox"
                  checked={isEnabled}
                  onChange={(e) => setIsEnabled(e.target.checked)}
                />
                Enable automatic Slack incident notifications
              </label>

              <div className="space-y-1.5 rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">
                  Lifecycle Event Preferences
                </div>
                <div className="grid grid-cols-2 gap-2 text-[11px] text-slate-300">
                  <label className="flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={eventPrefs.created}
                      onChange={(e) =>
                        setEventPrefs((p) => ({ ...p, created: e.target.checked }))
                      }
                    />
                    Incident Created / Critical
                  </label>
                  <label className="flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={eventPrefs.escalated}
                      onChange={(e) =>
                        setEventPrefs((p) => ({ ...p, escalated: e.target.checked }))
                      }
                    />
                    Incident Escalated
                  </label>
                  <label className="flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={eventPrefs.acknowledged}
                      onChange={(e) =>
                        setEventPrefs((p) => ({ ...p, acknowledged: e.target.checked }))
                      }
                    />
                    Incident Acknowledged
                  </label>
                  <label className="flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={eventPrefs.resolved}
                      onChange={(e) =>
                        setEventPrefs((p) => ({ ...p, resolved: e.target.checked }))
                      }
                    />
                    Incident Resolved
                  </label>
                </div>
              </div>

              {saveMut.isError ? (
                <div className="rounded border border-rose-500/40 bg-rose-500/10 p-2 text-rose-200">
                  {saveMut.error.message}
                </div>
              ) : null}
              {saveMut.isSuccess ? (
                <div className="rounded border border-emerald-500/40 bg-emerald-500/10 p-2 text-emerald-200">
                  Slack integration settings updated.
                </div>
              ) : null}

              <div className="flex flex-wrap gap-2">
                <button
                  type="submit"
                  disabled={saveMut.isPending}
                  className="rounded-lg bg-cyan-600 px-3.5 py-2 font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
                >
                  {saveMut.isPending ? "Saving..." : "Save Slack Config"}
                </button>
                {configured ? (
                  <button
                    type="button"
                    disabled={disableMut.isPending}
                    onClick={() => disableMut.mutate()}
                    className="rounded-lg border border-rose-500/40 px-3 py-2 text-rose-300 hover:bg-rose-500/15"
                  >
                    Clear &amp; Disable
                  </button>
                ) : null}
              </div>
            </form>
          )}
        </div>

        {/* Notification Simulator & Live Test */}
        <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 xl:col-span-7">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-semibold text-white">
              <Sparkles className="h-4 w-4 text-cyan-400" />
              Slack Notification Simulator &amp; Live Delivery Test
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label htmlFor="sim-slack-title" className="mb-1 block text-slate-400">
                Incident Details / Title
              </label>
              <input
                id="sim-slack-title"
                value={simTitle}
                onChange={(e) => setSimTitle(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
            </div>
            <div>
              <label htmlFor="sim-slack-services" className="mb-1 block text-slate-400">
                Affected Services (comma-separated)
              </label>
              <input
                id="sim-slack-services"
                value={simServices}
                onChange={(e) => setSimServices(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div>
              <label htmlFor="sim-slack-severity" className="mb-1 block text-slate-400">
                Severity
              </label>
              <select
                id="sim-slack-severity"
                value={simSeverity}
                onChange={(e) => setSimSeverity(e.target.value as IncidentSeverity)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
              >
                <option value="P1">P1 (Critical)</option>
                <option value="P2">P2 (High)</option>
                <option value="P3">P3 (Warning)</option>
                <option value="P4">P4 (Low)</option>
              </select>
            </div>
            <div>
              <label htmlFor="sim-slack-count" className="mb-1 block text-slate-400">
                Alert Count
              </label>
              <input
                id="sim-slack-count"
                type="number"
                min={1}
                max={500}
                value={simAlertCount}
                onChange={(e) => setSimAlertCount(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
            </div>
            <div>
              <label htmlFor="sim-slack-incident-id" className="mb-1 block text-slate-400">
                Existing Incident UUID (optional)
              </label>
              <input
                id="sim-slack-incident-id"
                value={simIncidentId}
                onChange={(e) => setSimIncidentId(e.target.value)}
                placeholder="Auto-generated if empty"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
              />
            </div>
          </div>

          {canOperate ? (
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                disabled={simMut.isPending}
                onClick={() => simMut.mutate("simulate")}
                className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-600 px-3.5 py-2 font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
              >
                <Sparkles className="h-3.5 w-3.5" />
                Simulate Slack Notification
              </button>
              <button
                type="button"
                disabled={simMut.isPending}
                onClick={() => simMut.mutate("test")}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3.5 py-2 font-semibold text-slate-200 hover:border-cyan-500/40 disabled:opacity-50"
              >
                <Send className="h-3.5 w-3.5 text-emerald-400" />
                Send Test Delivery
              </button>
            </div>
          ) : null}

          {simMut.isError ? (
            <div className="rounded border border-rose-500/40 bg-rose-500/10 p-2.5 text-rose-200">
              {simMut.error.message}
            </div>
          ) : null}

          {simOutput ? (
            <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-950 p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold text-white">Slack Notification Preview</span>
                <span
                  data-testid="slack-sim-mode"
                  className={`rounded-full px-2.5 py-0.5 font-mono text-[11px] font-semibold uppercase ${
                    simOutput.mode === "live"
                      ? "bg-emerald-500/20 text-emerald-300"
                      : simOutput.mode === "simulated"
                        ? "bg-cyan-500/20 text-cyan-300"
                        : simOutput.mode === "deduplicated"
                          ? "bg-amber-500/20 text-amber-300"
                          : "bg-rose-500/20 text-rose-300"
                  }`}
                >
                  {simOutput.mode}
                  {simOutput.status_code ? ` (HTTP ${simOutput.status_code})` : ""}
                </span>
              </div>
              {simOutput.reason ? (
                <div className="text-[11px] text-slate-400">{simOutput.reason}</div>
              ) : null}

              {simOutput.payload ? (
                <div className="space-y-3 rounded-lg border-l-4 border-rose-500 bg-slate-900 p-3.5">
                  <div className="font-semibold text-white">{simOutput.payload.text}</div>
                  <div className="grid grid-cols-2 gap-2 text-[11px] text-slate-300 sm:grid-cols-4">
                    <div>
                      <div className="text-slate-500">Incident ID</div>
                      <div className="font-mono text-white">
                        #{simOutput.payload.metadata.incident_number} (
                        {simOutput.payload.metadata.incident_id.slice(0, 8)})
                      </div>
                    </div>
                    <div>
                      <div className="text-slate-500">Severity</div>
                      <div className="font-semibold text-rose-300">
                        {simOutput.payload.metadata.severity}
                      </div>
                    </div>
                    <div>
                      <div className="text-slate-500">Affected Services</div>
                      <div className="text-cyan-300">
                        {simOutput.payload.metadata.affected_services.join(", ") || "unassigned"}
                      </div>
                    </div>
                    <div>
                      <div className="text-slate-500">Alert Count</div>
                      <div className="font-semibold text-white">
                        {simOutput.payload.metadata.alert_count}
                      </div>
                    </div>
                  </div>
                  <a
                    href={simOutput.payload.metadata.dashboard_link}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1.5 rounded bg-cyan-600/20 px-2.5 py-1 text-[11px] font-medium text-cyan-300 hover:bg-cyan-600/30"
                  >
                    Open Incident in IntelliTriage <ExternalLink className="h-3 w-3" />
                  </a>
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>

      {/* Recent Sanitized Delivery Telemetry */}
      <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-sm font-semibold text-white">
            <History className="h-4 w-4 text-cyan-400" />
            Recent Slack Delivery Status
          </div>
          <span className="text-[11px] text-slate-400">
            Failures recorded:{" "}
            <span className="font-mono font-semibold text-rose-300">
              {deliveriesData?.total_failed ?? 0}
            </span>
          </span>
        </div>

        {(deliveriesData?.items?.length ?? 0) === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-800 bg-slate-950/60 p-4 text-center text-slate-500">
            No Slack delivery logs recorded yet.
          </div>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-slate-800">
            <table className="w-full text-left text-[11px]">
              <thead className="bg-slate-950 text-slate-400">
                <tr>
                  <th className="px-3 py-2">Status</th>
                  <th className="px-3 py-2">Tag</th>
                  <th className="px-3 py-2">Attempts</th>
                  <th className="px-3 py-2">Note / Error</th>
                  <th className="px-3 py-2">Timestamp</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800 bg-slate-900/40 text-slate-300">
                {deliveriesData?.items.map((log) => (
                  <tr key={log.id}>
                    <td className="px-3 py-2 font-mono uppercase">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                          log.status === "sent"
                            ? "bg-emerald-500/20 text-emerald-300"
                            : log.status === "simulated"
                              ? "bg-cyan-500/20 text-cyan-300"
                              : "bg-rose-500/20 text-rose-300"
                        }`}
                      >
                        {log.status}
                      </span>
                    </td>
                    <td className="px-3 py-2 font-mono text-slate-400">
                      {log.dedup_tag ?? "-"}
                    </td>
                    <td className="px-3 py-2 tabular-nums">{log.attempt_count}</td>
                    <td className="px-3 py-2 text-slate-400">{log.error_message ?? "Delivered"}</td>
                    <td className="px-3 py-2 font-mono text-slate-400">
                      {new Date(log.sent_at).toLocaleString()}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
