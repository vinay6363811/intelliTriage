import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Zap, X } from "lucide-react";

import { simulatePrometheusAlert } from "../../api/incidents";
import type { AlertSeverity, IngestSummaryResponse } from "../../types/api";

export function SimulateAlertModal({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [alertName, setAlertName] = useState("HighHTTP5xxErrorRate");
  const [status, setStatus] = useState<"firing" | "resolved">("firing");
  const [severity, setSeverity] = useState<AlertSeverity>("critical");
  const [service, setService] = useState("checkout-api");
  const [env, setEnv] = useState("prod");
  const [cluster, setCluster] = useState("us-east-1");
  const [instance, setInstance] = useState("pod-checkout-7f9a");
  const [repeatCount, setRepeatCount] = useState(3);
  const [summary, setSummary] = useState("5xx error spike > 5% on checkout-api");
  const [result, setResult] = useState<IngestSummaryResponse | null>(null);

  const mutation = useMutation({
    mutationFn: simulatePrometheusAlert,
    onSuccess: (data) => {
      setResult(data);
      void queryClient.invalidateQueries({ queryKey: ["incidents"] });
      void queryClient.invalidateQueries({ queryKey: ["alerts"] });
      void queryClient.invalidateQueries({ queryKey: ["analytics"] });
    },
  });

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm">
      <div className="max-h-[90dvh] w-full max-w-lg overflow-y-auto rounded-2xl border border-slate-800 bg-slate-900 p-5 shadow-2xl">
        <div className="mb-4 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Zap className="h-5 w-5 text-cyan-400" />
            <h2 className="text-base font-semibold text-white">Simulate Prometheus Webhook</h2>
          </div>
          <button
            type="button"
            aria-label="Close modal"
            onClick={onClose}
            className="flex min-h-[40px] min-w-[40px] items-center justify-center rounded-lg text-slate-400 hover:bg-slate-800 hover:text-white"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            mutation.mutate({
              alert_name: alertName,
              status,
              severity,
              service,
              env,
              cluster,
              instance,
              summary,
              description: "Synthetic Alertmanager v4 webhook simulation",
              runbook_url: "https://runbooks.internal/http-5xx-spike",
              repeat_count: repeatCount,
            });
          }}
          className="space-y-3 text-sm"
        >
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs text-slate-400">Alert Name</label>
              <input
                value={alertName}
                onChange={(e) => setAlertName(e.target.value)}
                required
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Service</label>
              <input
                value={service}
                onChange={(e) => setService(e.target.value)}
                required
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div>
              <label className="mb-1 block text-xs text-slate-400">Status</label>
              <select
                value={status}
                onChange={(e) => setStatus(e.target.value as "firing" | "resolved")}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
              >
                <option value="firing">firing</option>
                <option value="resolved">resolved</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Severity</label>
              <select
                value={severity}
                onChange={(e) => setSeverity(e.target.value as AlertSeverity)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
              >
                <option value="critical">critical (P1)</option>
                <option value="high">high (P2)</option>
                <option value="warning">warning (P3)</option>
                <option value="info">info (P4)</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Batch Repeats</label>
              <input
                type="number"
                min={1}
                max={20}
                value={repeatCount}
                onChange={(e) => setRepeatCount(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div>
              <label className="mb-1 block text-xs text-slate-400">Env</label>
              <input
                value={env}
                onChange={(e) => setEnv(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Cluster</label>
              <input
                value={cluster}
                onChange={(e) => setCluster(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Instance</label>
              <input
                value={instance}
                onChange={(e) => setInstance(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
            </div>
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">Summary Annotation</label>
            <input
              value={summary}
              onChange={(e) => setSummary(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
            />
          </div>

          {result ? (
            <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 text-xs text-emerald-200">
              Received {result.received}: created {result.created_incidents} incident(s), attached{" "}
              {result.attached_alerts}, deduplicated {result.deduplicated_alerts}, resolved{" "}
              {result.resolved_alerts}, suppressed {result.suppressed_alerts}.
            </div>
          ) : null}

          {mutation.isError ? (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-2 text-xs text-rose-200">
              {mutation.error.message}
            </div>
          ) : null}

          <div className="flex flex-wrap justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={onClose}
              className="min-h-[44px] rounded-lg border border-slate-700 px-4 py-2 text-xs font-medium text-slate-300 hover:bg-slate-800"
            >
              Close
            </button>
            <button
              type="submit"
              disabled={mutation.isPending}
              className="min-h-[44px] rounded-lg bg-cyan-600 px-4 py-2 text-xs font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
            >
              {mutation.isPending ? "Injecting..." : "Send Alert Batch"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
