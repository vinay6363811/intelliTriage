import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  AlertOctagon,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  CopyCheck,
  Flame,
  Layers,
  Radio,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";

import { fetchIncidents } from "../../api/incidents";
import { fetchAnalyticsSummary } from "../../api/operations";
import { SeverityBadge, StatusBadge } from "../../components/ui/Badges";
import {
  AlertTrendsChart,
  IncidentTrendsChart,
  SeverityDistributionChart,
} from "../../components/ui/Charts";
import { useAuthStore } from "../../stores/authStore";
import { formatRelativeTime } from "../../utils/format";

export function OverviewDashboardPage() {
  const organization = useAuthStore((s) => s.organization);
  const [windowHours, setWindowHours] = useState(24);
  const { data, isLoading, isError, error, refetch, isFetching } = useQuery({
    queryKey: ["analytics", windowHours],
    queryFn: () => fetchAnalyticsSummary(windowHours),
  });

  const { data: criticalPage } = useQuery({
    queryKey: ["incidents", "critical-open"],
    queryFn: () =>
      fetchIncidents({
        statuses: ["triggered", "acknowledged", "investigating"],
        severities: ["P1"],
        limit: 5,
      }),
  });
  const criticalIncidents = criticalPage?.items ?? [];

  if (isLoading) {
    return (
      <div className="space-y-4">
        <div className="h-10 w-64 animate-pulse rounded-lg bg-slate-800/70" />
        <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
          {Array.from({ length: 8 }).map((_, i) => (
            <div key={i} className="h-24 animate-pulse rounded-xl bg-slate-900/70" />
          ))}
        </div>
      </div>
    );
  }

  if (isError || !data) {
    return (
      <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-6 text-sm text-rose-200">
        <div className="font-semibold">Failed to load dashboard telemetry</div>
        <p className="mt-1 text-xs text-rose-300">
          {error instanceof Error ? error.message : "Backend API unreachable"}
        </p>
        <button
          onClick={() => void refetch()}
          className="mt-3 rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-rose-500"
        >
          Retry
        </button>
      </div>
    );
  }

  const kpis = [
    {
      label: "Open Incidents",
      value: data.open_incidents,
      sub: `${data.total_incidents} total in window`,
      icon: Flame,
      tone: "text-amber-400",
    },
    {
      label: "Critical Incidents (P1)",
      value: data.critical_incidents,
      sub: "Active P1 severity",
      icon: AlertOctagon,
      tone: "text-rose-400",
    },
    {
      label: "High Incidents (P2)",
      value: data.high_incidents,
      sub: "Active P2 severity",
      icon: AlertTriangle,
      tone: "text-orange-400",
    },
    {
      label: "Warning Incidents (P3)",
      value: data.warning_incidents ?? 0,
      sub: "Active P3 severity",
      icon: ShieldCheck,
      tone: "text-amber-300",
    },
    {
      label: "Info Incidents (P4)",
      value: data.info_incidents ?? 0,
      sub: "Active P4 severity",
      icon: Layers,
      tone: "text-sky-300",
    },
    {
      label: "Resolved Incidents",
      value: data.resolved_incidents,
      sub: `Closed in last ${windowHours}h`,
      icon: CheckCircle2,
      tone: "text-emerald-400",
    },
    {
      label: "Active Alerts",
      value: data.active_alerts ?? 0,
      sub: `${data.unique_alerts} unique signatures`,
      icon: Activity,
      tone: "text-sky-400",
    },
    {
      label: "Total Alerts",
      value: data.total_alerts,
      sub: "Total alert hits received",
      icon: Radio,
      tone: "text-cyan-400",
    },
    {
      label: "Duplicate Alerts",
      value: data.duplicate_alerts,
      sub: "Noise filtered in place",
      icon: CopyCheck,
      tone: "text-indigo-400",
    },
    {
      label: "Alert Reduction",
      value: `${data.noise_reduction_ratio}%`,
      sub: `${data.deduplicated_events} dedup + ${data.suppressed_events} silenced`,
      icon: ShieldCheck,
      tone: "text-emerald-400",
    },
  ];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-bold text-white">Overview Dashboard</h1>
            {organization ? (
              <span
                data-testid="overview-org-badge"
                className="rounded-full border border-slate-700 bg-slate-900 px-2.5 py-0.5 text-[11px] font-medium text-cyan-300"
              >
                {organization.name} ({organization.slug})
              </span>
            ) : null}
          </div>
          <p className="text-xs text-slate-400">
            Live Prometheus alert ingestion, deduplication efficiency, and active incident posture.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <select
            value={windowHours}
            onChange={(e) => setWindowHours(Number(e.target.value))}
            className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white"
          >
            <option value={24}>Last 24 Hours</option>
            <option value={168}>Last 7 Days</option>
            <option value={720}>Last 30 Days</option>
          </select>
          <button
            onClick={() => void refetch()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-slate-200 hover:bg-slate-800"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isFetching ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {/* 10 Operational KPI Cards */}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        {kpis.map(({ label, value, sub, icon: Icon, tone }) => (
          <div key={label} className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>{label}</span>
              <Icon className={`h-4 w-4 ${tone}`} />
            </div>
            <div className="mt-2 tabular-nums text-2xl font-bold text-white">{value}</div>
            <div className="mt-1 text-[11px] text-slate-500">{sub}</div>
          </div>
        ))}
      </div>

      {/* Live Critical Incidents Banner */}
      {criticalIncidents.length > 0 ? (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4">
          <div className="mb-2.5 flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-semibold text-rose-200">
              <AlertOctagon className="h-4 w-4 text-rose-400" />
              Active Critical Incidents ({criticalIncidents.length})
            </div>
            <Link to="/incidents" className="text-xs font-medium text-rose-300 hover:underline">
              Open Incident Management →
            </Link>
          </div>
          <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
            {criticalIncidents.map((inc) => (
              <Link
                key={inc.id}
                to={`/incidents/${inc.id}`}
                className="flex items-center justify-between gap-2 rounded-lg border border-rose-500/30 bg-slate-950/80 px-3 py-2 text-xs hover:border-rose-400"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-slate-400">#{inc.incident_number}</span>
                    <SeverityBadge severity={inc.severity} />
                    <StatusBadge status={inc.status} />
                  </div>
                  <div className="mt-1 truncate font-semibold text-white">{inc.title}</div>
                </div>
                <span className="shrink-0 text-[11px] text-slate-400">
                  {formatRelativeTime(inc.last_alert_at)}
                </span>
              </Link>
            ))}
          </div>
        </div>
      ) : null}

      {/* Charts Row */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <div className="mb-4 flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">Severity Distribution</h2>
            <Link to="/analytics" className="text-xs text-cyan-400 hover:underline">
              Full Analytics
            </Link>
          </div>
          <SeverityDistributionChart buckets={data.incidents_by_severity} />
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <h2 className="mb-4 text-sm font-semibold text-white">Incident Trends Over Time</h2>
          <IncidentTrendsChart points={data.incident_trends ?? []} />
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <h2 className="mb-4 text-sm font-semibold text-white">Alert Ingestion &amp; Dedup Trends</h2>
          <AlertTrendsChart points={data.alert_trends} />
        </div>
      </div>

      {/* Service Health + Recent Incident Activity */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <div className="mb-3 flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-semibold text-white">
              <Layers className="h-4 w-4 text-cyan-400" />
              Service Health
            </div>
            <Link
              to="/services"
              className="inline-flex items-center gap-1 text-xs text-cyan-400 hover:underline"
            >
              View All <ArrowRight className="h-3 w-3" />
            </Link>
          </div>

          {data.service_health.length === 0 ? (
            <div className="text-xs text-slate-500">No services registered yet.</div>
          ) : (
            <div className="space-y-2 text-xs">
              {data.service_health.map((svc) => (
                <div
                  key={svc.service_id}
                  className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2.5"
                >
                  <div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-semibold text-white">{svc.name}</span>
                      {(svc.environments ?? []).map((env) => (
                        <span
                          key={env}
                          className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300"
                        >
                          {env}
                        </span>
                      ))}
                    </div>
                    <div className="font-mono text-[11px] text-slate-500">{svc.slug}</div>
                  </div>
                  <div className="flex items-center gap-3">
                    {svc.highest_severity ? (
                      <SeverityBadge severity={svc.highest_severity} />
                    ) : null}
                    <span className="tabular-nums text-slate-400">
                      {svc.open_incidents} open / {svc.firing_alerts} active
                    </span>
                    <span
                      className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold capitalize ${
                        svc.health_status === "critical"
                          ? "bg-rose-500/20 text-rose-300"
                          : svc.health_status === "degraded"
                            ? "bg-amber-500/20 text-amber-300"
                            : "bg-emerald-500/15 text-emerald-300"
                      }`}
                    >
                      {svc.health_status}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">Recent Incident Activity</h2>
            <Link
              to="/incidents"
              className="inline-flex items-center gap-1 text-xs text-cyan-400 hover:underline"
            >
              Triage Queue <ArrowRight className="h-3 w-3" />
            </Link>
          </div>

          {data.recent_activity.length === 0 ? (
            <div className="text-xs text-slate-500">
              No incident activity recorded yet. Send an alert from the Simulator or Alertmanager.
            </div>
          ) : (
            <div className="space-y-2 text-xs">
              {data.recent_activity.map((act) => (
                <Link
                  key={act.id}
                  to={`/incidents/${act.incident_id}`}
                  className="block rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2.5 hover:border-slate-700"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <SeverityBadge severity={act.severity} />
                      <span className="font-mono text-slate-400">#{act.incident_number}</span>
                      <span className="font-semibold uppercase text-cyan-300">{act.action}</span>
                    </div>
                    <span className="shrink-0 text-[11px] text-slate-500">
                      {formatRelativeTime(act.created_at)}
                    </span>
                  </div>
                  <div className="mt-1 truncate text-slate-200">{act.incident_title}</div>
                  {act.comment ? (
                    <div className="mt-1 truncate text-[11px] text-slate-400">“{act.comment}”</div>
                  ) : null}
                </Link>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
