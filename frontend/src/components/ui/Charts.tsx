import type { AlertTrendPoint, IncidentTrendPoint } from "../../types/api";

const SEV_COLOR: Record<string, string> = {
  P1: "bg-rose-500",
  P2: "bg-orange-500",
  P3: "bg-amber-400",
  P4: "bg-sky-400",
};

export function SeverityDistributionChart({
  buckets,
}: {
  buckets: Array<{ key: string; count: number }>;
}) {
  const ordered = ["P1", "P2", "P3", "P4"].map((sev) => ({
    key: sev,
    count: buckets.find((b) => b.key === sev)?.count ?? 0,
  }));
  const max = Math.max(1, ...ordered.map((o) => o.count));
  const total = ordered.reduce((acc, o) => acc + o.count, 0);

  if (total === 0) {
    return (
      <div className="flex h-44 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-500">
        No incidents recorded in selected window.
      </div>
    );
  }

  return (
    <div className="space-y-3 text-xs">
      {ordered.map((row) => (
        <div key={row.key} className="space-y-1">
          <div className="flex justify-between text-slate-300">
            <span className="font-semibold">{row.key}</span>
            <span className="tabular-nums font-mono text-slate-400">
              {row.count} ({Math.round((row.count / total) * 100)}%)
            </span>
          </div>
          <div className="h-2.5 overflow-hidden rounded-full bg-slate-800">
            <div
              className={`h-full rounded-full transition-all ${SEV_COLOR[row.key] || "bg-cyan-500"}`}
              style={{ width: `${(row.count / max) * 100}%` }}
            />
          </div>
        </div>
      ))}
    </div>
  );
}

export function AlertTrendsChart({ points }: { points: AlertTrendPoint[] }) {
  if (points.length === 0) {
    return (
      <div className="flex h-44 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-500">
        No alert ingestion trend events recorded in selected window.
      </div>
    );
  }

  const maxVal = Math.max(1, ...points.map((p) => p.total_events));
  const chartHeight = 140;

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-4 text-[11px] text-slate-400">
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-sm bg-cyan-500" />
          Unique Alerts
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-sm bg-amber-500/80" />
          Deduplicated Repeats
        </span>
      </div>

      <div className="flex h-44 items-end gap-2 overflow-x-auto rounded-lg border border-slate-800/70 bg-slate-950/60 px-3 pb-2 pt-4">
        {points.map((pt) => {
          const uniquePx = Math.max(pt.unique_alerts > 0 ? 4 : 0, (pt.unique_alerts / maxVal) * chartHeight);
          const dupPx = Math.max(pt.duplicate_events > 0 ? 4 : 0, (pt.duplicate_events / maxVal) * chartHeight);
          return (
            <div key={pt.bucket} className="flex min-w-[36px] flex-1 flex-col items-center gap-1.5">
              <div
                className="flex w-full max-w-[28px] flex-col justify-end overflow-hidden rounded-t"
                style={{ height: `${chartHeight}px` }}
                title={`${pt.bucket}: ${pt.unique_alerts} unique, ${pt.duplicate_events} duplicates`}
              >
                <div className="w-full bg-amber-500/80" style={{ height: `${dupPx}px` }} />
                <div className="w-full bg-cyan-500" style={{ height: `${uniquePx}px` }} />
              </div>
              <span className="truncate text-[10px] text-slate-500">{pt.bucket.slice(-5)}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function IncidentTrendsChart({ points }: { points: IncidentTrendPoint[] }) {
  if (points.length === 0) {
    return (
      <div className="flex h-44 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-500">
        No incidents triggered or resolved in selected window.
      </div>
    );
  }

  const maxVal = Math.max(
    1,
    ...points.map((p) => Math.max(p.triggered_incidents, p.resolved_incidents)),
  );
  const chartHeight = 140;

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-4 text-[11px] text-slate-400">
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-sm bg-rose-500" />
          Triggered Incidents
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-sm bg-emerald-500" />
          Resolved Incidents
        </span>
      </div>

      <div className="flex h-44 items-end gap-2.5 overflow-x-auto rounded-lg border border-slate-800/70 bg-slate-950/60 px-3 pb-2 pt-4">
        {points.map((pt) => {
          const trigPx = Math.max(
            pt.triggered_incidents > 0 ? 4 : 0,
            (pt.triggered_incidents / maxVal) * chartHeight,
          );
          const resPx = Math.max(
            pt.resolved_incidents > 0 ? 4 : 0,
            (pt.resolved_incidents / maxVal) * chartHeight,
          );
          return (
            <div key={pt.bucket} className="flex min-w-[40px] flex-1 flex-col items-center gap-1.5">
              <div
                className="flex items-end gap-1"
                style={{ height: `${chartHeight}px` }}
                title={`${pt.bucket}: ${pt.triggered_incidents} triggered, ${pt.resolved_incidents} resolved`}
              >
                <div className="w-2.5 rounded-t bg-rose-500" style={{ height: `${trigPx}px` }} />
                <div className="w-2.5 rounded-t bg-emerald-500" style={{ height: `${resPx}px` }} />
              </div>
              <span className="truncate text-[10px] text-slate-500">{pt.bucket.slice(-5)}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}
