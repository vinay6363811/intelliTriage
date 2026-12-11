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

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            {/* Recurring Issues */}
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <div className="mb-3 flex items-center justify-between">
                <h2 className="text-sm font-semibold text-white">Recurring Issue Clusters</h2>
                <span className="text-[11px] text-slate-400">
                  Grouped by correlation signature
                </span>
              </div>
              {(data.recurring_issues?.length ?? 0) === 0 ? (
                <div className="text-xs text-slate-500">
                  No recurring incident clusters in the selected window.
                </div>
              ) : (
                <div className="space-y-2 text-xs">
                  {data.recurring_issues!.map((item) => (
                    <div
                      key={item.correlation_key}
                      className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950 px-3 py-2"
                    >
                      <div className="min-w-0">
                        <div className="truncate font-semibold text-white">{item.title}</div>
                        <div className="truncate font-mono text-[11px] text-slate-400">
                          {item.service_slug ?? "unmapped"} • {item.correlation_key}
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-2 font-mono text-[11px]">
                        <span className="rounded bg-slate-800 px-2 py-0.5 text-cyan-300">
                          {item.incident_count} incident(s)
                        </span>
                        <span className="rounded bg-amber-500/15 px-2 py-0.5 text-amber-300">
                          {item.total_alert_hits} hits ({item.highest_severity})
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Deterministic Root-Cause Analysis Summary */}
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <div className="mb-3 flex items-center justify-between">
                <h2 className="text-sm font-semibold text-white">
                  Root-Cause Analysis Summary
                </h2>
                <span className="text-[11px] text-slate-400">Rule-based correlation classes</span>
              </div>
              {(data.root_cause_summaries?.length ?? 0) === 0 ? (
                <div className="text-xs text-slate-500">
                  No incidents available for root-cause classification in this window.
                </div>
              ) : (
                <div className="space-y-2 text-xs">
                  {data.root_cause_summaries!.map((rca) => (
                    <div
                      key={rca.category}
                      className="rounded-lg border border-slate-800 bg-slate-950 px-3 py-2"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-cyan-200">{rca.label}</span>
                        <span className="font-mono text-[11px] text-slate-300">
                          {rca.incident_count} ({rca.percentage}%)
                        </span>
                      </div>
                      {rca.sample_title ? (
                        <div className="mt-1 truncate text-[11px] text-slate-400">
                          Example: {rca.sample_title}
                        </div>
                      ) : null}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* Severity Trends Table */}
          {(data.severity_trends?.length ?? 0) > 0 ? (
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <h2 className="mb-3 text-sm font-semibold text-white">
                Severity Trends Over Time (P1–P4)
              </h2>
              <div className="overflow-x-auto rounded-lg border border-slate-800">
                <table className="w-full text-left text-xs">
                  <thead className="bg-slate-950 text-slate-400">
                    <tr>
                      <th className="px-3 py-2">Bucket</th>
                      <th className="px-3 py-2">P1</th>
                      <th className="px-3 py-2">P2</th>
                      <th className="px-3 py-2">P3</th>
                      <th className="px-3 py-2">P4</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800 bg-slate-900/40 font-mono text-slate-200">
                    {data.severity_trends!.map((row) => (
                      <tr key={row.bucket}>
                        <td className="px-3 py-2 text-slate-400">{row.bucket}</td>
                        <td className="px-3 py-2 text-rose-300">{row.p1}</td>
                        <td className="px-3 py-2 text-orange-300">{row.p2}</td>
                        <td className="px-3 py-2 text-amber-300">{row.p3}</td>
                        <td className="px-3 py-2 text-sky-300">{row.p4}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}
