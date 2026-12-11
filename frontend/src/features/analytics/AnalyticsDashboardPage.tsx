import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Activity, Clock, Flame, ShieldAlert } from "lucide-react";

import { fetchAnalyticsSummary } from "../../api/operations";
import { AlertTrendsChart, SeverityDistributionChart } from "../../components/ui/Charts";
import { formatDurationSeconds } from "../../utils/format";

export function AnalyticsDashboardPage() {
  const [windowHours, setWindowHours] = useState(24);
  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["analytics", windowHours],
    queryFn: () => fetchAnalyticsSummary(windowHours),
  });

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-white">Analytics &amp; Reliability Metrics</h1>
          <p className="text-xs text-slate-400">
            MTTA, MTTR, alert deduplication efficiency, and multi-day trend telemetry.
          </p>
        </div>

        <select
          value={windowHours}
          onChange={(e) => setWindowHours(Number(e.target.value))}
          className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white"
        >
          <option value={24}>Last 24 Hours</option>
          <option value={168}>Last 7 Days</option>
          <option value={720}>Last 30 Days</option>
        </select>
      </div>

      {isError ? (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-200">
          Failed to load analytics: {error instanceof Error ? error.message : "API error"}{" "}
          <button onClick={() => void refetch()} className="ml-2 underline">
            Retry
          </button>
        </div>
      ) : isLoading || !data ? (
        <div className="p-6 text-sm text-slate-400">Calculating operational metrics...</div>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <div className="flex items-center justify-between text-xs text-slate-400">
                Open Incidents <Flame className="h-4 w-4 text-rose-400" />
              </div>
              <div className="mt-2 tabular-nums text-2xl font-bold text-white">
                {data.open_incidents}
              </div>
              <div className="mt-1 text-[11px] text-slate-500">
                {data.total_incidents} triggered in window
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <div className="flex items-center justify-between text-xs text-slate-400">
                Mean Time to Ack (MTTA) <Clock className="h-4 w-4 text-amber-400" />
              </div>
              <div className="mt-2 tabular-nums text-2xl font-bold text-white">
                {formatDurationSeconds(data.mtta_seconds)}
              </div>
              <div className="mt-1 text-[11px] text-slate-500">First trigger → ack</div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <div className="flex items-center justify-between text-xs text-slate-400">
                Mean Time to Resolve (MTTR) <Activity className="h-4 w-4 text-emerald-400" />
              </div>
              <div className="mt-2 tabular-nums text-2xl font-bold text-white">
                {formatDurationSeconds(data.mttr_seconds)}
              </div>
              <div className="mt-1 text-[11px] text-slate-500">
                {data.resolved_incidents} resolved
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <div className="flex items-center justify-between text-xs text-slate-400">
                Alert Noise Reduction <ShieldAlert className="h-4 w-4 text-cyan-400" />
              </div>
              <div className="mt-2 tabular-nums text-2xl font-bold text-cyan-300">
                {data.noise_reduction_ratio}%
              </div>
              <div className="mt-1 text-[11px] text-slate-500">
                {data.deduplicated_events} dedup + {data.suppressed_events} silenced of{" "}
                {data.total_alert_events}
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <h2 className="mb-3 text-sm font-semibold text-white">Severity Distribution</h2>
              <SeverityDistributionChart buckets={data.incidents_by_severity} />
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <h2 className="mb-3 text-sm font-semibold text-white">Alert Ingestion Trends</h2>
              <AlertTrendsChart points={data.alert_trends} />
            </div>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <h2 className="mb-3 text-sm font-semibold text-white">Top Noisy Alerts (Total Hits)</h2>
            {data.top_noisy_alerts.length === 0 ? (
              <div className="text-xs text-slate-500">No alert hits recorded yet.</div>
            ) : (
              <div className="grid grid-cols-1 gap-2 text-xs md:grid-cols-2">
                {data.top_noisy_alerts.map((b) => (
                  <div
                    key={b.key}
                    className="flex items-center justify-between rounded-lg bg-slate-950 px-3 py-2"
                  >
                    <span className="font-mono text-slate-200">{b.key}</span>
                    <span className="tabular-nums rounded bg-slate-800 px-2 py-0.5 font-mono text-cyan-300">
                      {b.count} hits
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
