import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowUpDown, ChevronLeft, ChevronRight, Filter, History, Search, X } from "lucide-react";

import { fetchAlertEvents, fetchAlerts } from "../../api/alerts";
import { SafeExternalLink, SeverityBadge, StatusBadge } from "../../components/ui/Badges";
import { formatRelativeTime } from "../../utils/format";

const PAGE_SIZE = 20;

export function AlertExplorerPage() {
  const navigate = useNavigate();
  const [status, setStatus] = useState("");
  const [severity, setSeverity] = useState("");
  const [source, setSource] = useState("");
  const [serviceFilter, setServiceFilter] = useState("");
  const [envFilter, setEnvFilter] = useState("");
  const [labelFilter, setLabelFilter] = useState("");
  const [searchQ, setSearchQ] = useState("");
  const [sortBy, setSortBy] = useState("last_seen_at");
  const [sortOrder, setSortOrder] = useState<"asc" | "desc">("desc");
  const [page, setPage] = useState(0);
  const [inspectAlertId, setInspectAlertId] = useState<string | null>(null);

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: [
      "alerts",
      status,
      severity,
      source,
      serviceFilter,
      envFilter,
      labelFilter,
      searchQ,
      sortBy,
      sortOrder,
      page,
    ],
    queryFn: () =>
      fetchAlerts({
        status: status || undefined,
        severity: severity || undefined,
        source: source || undefined,
        service: serviceFilter || undefined,
        env: envFilter || undefined,
        label: labelFilter || undefined,
        q: searchQ || undefined,
        sortBy,
        sortOrder,
        limit: PAGE_SIZE,
        offset: page * PAGE_SIZE,
      }),
  });

  const { data: events = [], isLoading: eventsLoading } = useQuery({
    queryKey: ["alert-events", inspectAlertId],
    queryFn: () => fetchAlertEvents(inspectAlertId!),
    enabled: Boolean(inspectAlertId),
  });

  const alerts = data?.items ?? [];
  const total = data?.total ?? 0;
  const deduplicatedTotal = alerts.reduce((sum, a) => sum + (a.duplicate_count ?? 0), 0);
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-xl font-bold text-white">Live Alerts</h1>
          <p className="text-xs text-slate-400">
            Deduplicated alert feed with original occurrence tracking, source tags, and event history.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400 tabular-nums">
          <span>{total} total alert record(s)</span>
          <span className="rounded bg-cyan-500/15 px-2 py-0.5 font-mono text-cyan-300">
            {deduplicatedTotal} deduplicated
          </span>
        </div>
      </div>

      {/* Search, Filtering & Sorting */}
      <div className="grid grid-cols-1 gap-2.5 rounded-xl border border-slate-800 bg-slate-900/60 p-3 md:grid-cols-8">
        <div className="relative md:col-span-2">
          <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-500" />
          <input
            value={searchQ}
            onChange={(e) => {
              setPage(0);
              setSearchQ(e.target.value);
            }}
            placeholder="Search alert name or dedup key..."
            className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2 pl-8 pr-3 text-xs text-white"
          />
        </div>

        <input
          value={serviceFilter}
          onChange={(e) => {
            setPage(0);
            setServiceFilter(e.target.value);
          }}
          placeholder="Service (e.g. checkout-api)"
          aria-label="Filter by service"
          className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-xs text-white"
        />

        <input
          value={envFilter}
          onChange={(e) => {
            setPage(0);
            setEnvFilter(e.target.value);
          }}
          placeholder="Env (e.g. prod)"
          aria-label="Filter by environment"
          className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-xs text-white"
        />

        <div className="relative">
          <Filter className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-500" />
          <input
            value={labelFilter}
            onChange={(e) => {
              setPage(0);
              setLabelFilter(e.target.value);
            }}
            placeholder="label (key:value)"
            className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2 pl-8 pr-3 text-xs text-white"
          />
        </div>

        <select
          aria-label="Filter by status"
          value={status}
          onChange={(e) => {
            setPage(0);
            setStatus(e.target.value);
          }}
          className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-xs text-white"
        >
          <option value="">All Statuses</option>
          <option value="firing">firing</option>
          <option value="resolved">resolved</option>
          <option value="suppressed">suppressed</option>
          <option value="expired">expired</option>
        </select>

        <select
          aria-label="Filter by severity"
          value={severity}
          onChange={(e) => {
            setPage(0);
            setSeverity(e.target.value);
          }}
          className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-xs text-white"
        >
          <option value="">All Severities</option>
          <option value="critical">critical</option>
          <option value="high">high</option>
          <option value="warning">warning</option>
          <option value="info">info</option>
        </select>

        <div className="flex gap-1.5">
          <select
            aria-label="Sort alerts"
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value)}
            className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 text-xs text-white"
          >
            <option value="last_seen_at">Sort: Last Seen</option>
            <option value="occurrence_count">Sort: Hit Count</option>
            <option value="severity">Sort: Severity</option>
            <option value="alert_name">Sort: Alert Name</option>
            <option value="first_seen_at">Sort: First Seen</option>
          </select>
          <button
            type="button"
            onClick={() => setSortOrder((o) => (o === "desc" ? "asc" : "desc"))}
            title={`Order: ${sortOrder}`}
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 text-slate-300 hover:text-white"
          >
            <ArrowUpDown className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Source Quick Filter */}
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="text-slate-500">Source:</span>
        {["", "prometheus", "custom", "custom-monitor", "grafana"].map((src) => (
          <button
            key={src || "all"}
            onClick={() => {
              setPage(0);
              setSource(src);
            }}
            className={`rounded-lg border px-2.5 py-1 ${
              source === src
                ? "border-cyan-500/50 bg-cyan-500/15 text-cyan-200"
                : "border-slate-800 bg-slate-900 text-slate-400 hover:text-white"
            }`}
          >
            {src || "All"}
          </button>
        ))}
      </div>

      {isError ? (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-200">
          Failed to fetch alerts: {error instanceof Error ? error.message : "Unknown error"}{" "}
          <button onClick={() => void refetch()} className="ml-2 underline">
            Retry
          </button>
        </div>
      ) : isLoading ? (
        <div className="space-y-2.5">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="h-24 animate-pulse rounded-xl bg-slate-900/60" />
          ))}
        </div>
      ) : alerts.length === 0 ? (
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-8 text-center text-sm text-slate-400">
          No alerts match your current filters.
        </div>
      ) : (
        <div className="space-y-2.5">
          {alerts.map((alert) => {
            const svc = alert.labels?.service || alert.labels?.app;
            const env = alert.labels?.env || alert.labels?.environment;
            return (
              <div
                key={alert.id}
                className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <SeverityBadge severity={alert.severity} />
                    <StatusBadge status={alert.status} />
                    <span className="text-sm font-semibold text-white">{alert.alert_name}</span>
                    <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                      {alert.source}
                    </span>
                    {svc ? (
                      <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-cyan-300">
                        svc: {svc}
                      </span>
                    ) : null}
                    {env ? (
                      <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                        env: {env}
                      </span>
                    ) : null}
                    <span className="tabular-nums rounded bg-cyan-500/15 px-2 py-0.5 font-mono text-cyan-300">
                      {alert.occurrence_count}x ({alert.duplicate_count} dup)
                    </span>
                  </div>

                <div className="flex flex-wrap items-center gap-2.5">
                  <span className="text-slate-400">
                    First: {formatRelativeTime(alert.first_seen_at)} • Last:{" "}
                    {formatRelativeTime(alert.last_seen_at)}
                  </span>
                  <SafeExternalLink href={alert.annotations.runbook_url} label="Runbook" />
                  {alert.incident_id ? (
                    <button
                      onClick={() => navigate(`/incidents/${alert.incident_id}`)}
                      className="min-h-[36px] rounded px-1.5 font-medium text-cyan-400 hover:underline"
                    >
                      Open Incident
                    </button>
                  ) : null}
                  <button
                    onClick={() => setInspectAlertId(alert.id)}
                    className="inline-flex min-h-[36px] items-center gap-1 rounded border border-slate-700 px-2.5 py-1 text-slate-300 hover:bg-slate-800"
                  >
                    <History className="h-3.5 w-3.5" />
                    History
                  </button>
                </div>
              </div>

              <div className="mt-2 truncate font-mono text-[11px] text-slate-500">
                dedup_key: {alert.dedup_key}
              </div>

              <div className="mt-2 flex flex-wrap gap-1.5">
                {Object.entries(alert.labels).map(([k, v]) => (
                  <span
                    key={k}
                    className="rounded bg-slate-950 px-2 py-0.5 font-mono text-[11px] text-slate-300 ring-1 ring-slate-800"
                  >
                    {k}={v}
                  </span>
                ))}
              </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Pagination */}
      {total > PAGE_SIZE ? (
        <div className="flex items-center justify-between pt-2 text-xs text-slate-400">
          <span>
            Page {page + 1} of {totalPages}
          </span>
          <div className="flex gap-2">
            <button
              disabled={page === 0}
              onClick={() => setPage((p) => Math.max(0, p - 1))}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 disabled:opacity-40"
            >
              <ChevronLeft className="h-4 w-4" /> Prev
            </button>
            <button
              disabled={page + 1 >= totalPages}
              onClick={() => setPage((p) => p + 1)}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 disabled:opacity-40"
            >
              Next <ChevronRight className="h-4 w-4" />
            </button>
          </div>
        </div>
      ) : null}

      {inspectAlertId ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm">
          <div className="flex max-h-[90dvh] w-full max-w-lg flex-col rounded-2xl border border-slate-800 bg-slate-900 p-5">
            <div className="mb-3 flex items-center justify-between">
              <h3 className="text-sm font-semibold text-white">Preserved Alert Event History</h3>
              <button
                type="button"
                aria-label="Close alert history"
                onClick={() => setInspectAlertId(null)}
                className="flex min-h-[40px] min-w-[40px] items-center justify-center rounded-lg text-slate-400 hover:bg-slate-800 hover:text-white"
              >
                <X className="h-5 w-5" />
              </button>
            </div>
            <div className="flex-1 space-y-2 overflow-y-auto text-xs">
              {eventsLoading ? (
                <div className="text-slate-400">Loading history...</div>
              ) : (
                events.map((ev) => (
                  <div key={ev.id} className="rounded border border-slate-800 bg-slate-950 p-2.5">
                    <div className="flex justify-between">
                      <span className="font-semibold uppercase text-cyan-300">{ev.event_type}</span>
                      <span className="text-slate-400">{formatRelativeTime(ev.received_at)}</span>
                    </div>
                    <pre className="mt-1 overflow-x-auto text-[11px] text-slate-400">
                      {JSON.stringify(ev.payload, null, 2)}
                    </pre>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
