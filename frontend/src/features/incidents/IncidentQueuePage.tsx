import { useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowUpDown,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Merge,
  Search,
  SearchCode,
  ShieldCheck,
} from "lucide-react";

import {
  acknowledgeIncident,
  fetchIncidents,
  investigateIncident,
  mergeIncidents,
  resolveIncident,
} from "../../api/incidents";
import { fetchServices } from "../../api/operations";
import { SeverityBadge, StatusBadge } from "../../components/ui/Badges";
import { canOperateIntegrations, useAuthStore } from "../../stores/authStore";
import { useUIStore } from "../../stores/uiStore";
import type { IncidentSeverity, IncidentStatus } from "../../types/api";
import { formatRelativeTime } from "../../utils/format";
import { IncidentDetailView } from "./IncidentDetailView";

const ALL_STATUSES: IncidentStatus[] = ["triggered", "acknowledged", "investigating", "resolved"];
const ALL_SEVERITIES: IncidentSeverity[] = ["P1", "P2", "P3", "P4"];
const PAGE_SIZE = 20;

export function IncidentQueuePage() {
  const { id: routeIncidentId } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const user = useAuthStore((s) => s.user);
  const organization = useAuthStore((s) => s.organization);
  const canTriage = canOperateIntegrations(user, organization);

  const {
    statusFilter,
    severityFilter,
    searchQuery,
    selectedIncidentId,
    setStatusFilter,
    setSeverityFilter,
    setSearchQuery,
    setSelectedIncidentId,
  } = useUIStore();

  const [serviceFilter, setServiceFilter] = useState("");
  const [sortBy, setSortBy] = useState("priority_score");
  const [sortOrder, setSortOrder] = useState<"asc" | "desc">("desc");
  const [page, setPage] = useState(0);
  const [mergeSelection, setMergeSelection] = useState<string[]>([]);
  const searchInputRef = useRef<HTMLInputElement>(null);

  const activeId = routeIncidentId || selectedIncidentId;

  const { data: services = [] } = useQuery({
    queryKey: ["services"],
    queryFn: fetchServices,
  });

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: [
      "incidents",
      statusFilter,
      severityFilter,
      serviceFilter,
      searchQuery,
      sortBy,
      sortOrder,
      page,
    ],
    queryFn: () =>
      fetchIncidents({
        statuses: statusFilter,
        severities: severityFilter,
        serviceId: serviceFilter || undefined,
        q: searchQuery || undefined,
        sortBy,
        sortOrder,
        limit: PAGE_SIZE,
        offset: page * PAGE_SIZE,
      }),
  });

  const incidents = data?.items ?? [];
  const total = data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["incidents"] });
    void queryClient.invalidateQueries({ queryKey: ["analytics"] });
  };

  const ackMut = useMutation({
    mutationFn: (id: string) => acknowledgeIncident(id),
    onSuccess: invalidate,
  });

  const investigateMut = useMutation({
    mutationFn: (id: string) => investigateIncident(id),
    onSuccess: invalidate,
  });

  const resolveMut = useMutation({
    mutationFn: (id: string) => resolveIncident(id),
    onSuccess: invalidate,
  });

  const mergeMut = useMutation({
    mutationFn: ({ target, sources }: { target: string; sources: string[] }) =>
      mergeIncidents(target, sources, "Merged from triage queue"),
    onSuccess: (merged) => {
      setMergeSelection([]);
      setSelectedIncidentId(merged.id);
      invalidate();
    },
  });

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (e.key === "/") {
        e.preventDefault();
        searchInputRef.current?.focus();
        return;
      }
      if (incidents.length === 0) return;
      const idx = incidents.findIndex((i) => i.id === activeId);
      if (e.key === "j") {
        const next = incidents[Math.min(incidents.length - 1, idx + 1)];
        if (next) setSelectedIncidentId(next.id);
      } else if (e.key === "k") {
        const prev = incidents[Math.max(0, idx - 1)];
        if (prev) setSelectedIncidentId(prev.id);
      } else if (e.key === "a" && activeId && canTriage) {
        ackMut.mutate(activeId);
      } else if (e.key === "r" && activeId && canTriage) {
        resolveMut.mutate(activeId);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [incidents, activeId, canTriage, ackMut, resolveMut, setSelectedIncidentId]);

  const toggleStatus = (st: IncidentStatus) => {
    setPage(0);
    setStatusFilter(
      statusFilter.includes(st) ? statusFilter.filter((s) => s !== st) : [...statusFilter, st],
    );
  };

  const toggleSeverity = (sev: IncidentSeverity) => {
    setPage(0);
    setSeverityFilter(
      severityFilter.includes(sev)
        ? severityFilter.filter((s) => s !== sev)
        : [...severityFilter, sev],
    );
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-white">
            {routeIncidentId ? "Incident Details" : "Incident Management"}
          </h1>
          <p className="text-xs text-slate-400">
            Shortcuts: <kbd className="rounded bg-slate-800 px-1.5 py-0.5">j/k</kbd> select,{" "}
            <kbd className="rounded bg-slate-800 px-1.5 py-0.5">a</kbd> ack,{" "}
            <kbd className="rounded bg-slate-800 px-1.5 py-0.5">r</kbd> resolve,{" "}
            <kbd className="rounded bg-slate-800 px-1.5 py-0.5">/</kbd> search
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs text-slate-400 tabular-nums">{total} incident(s)</span>
          {canTriage && mergeSelection.length >= 2 ? (
            <button
              onClick={() =>
                mergeMut.mutate({
                  target: mergeSelection[0],
                  sources: mergeSelection.slice(1),
                })
              }
              disabled={mergeMut.isPending}
              className="inline-flex min-h-[40px] items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-2 text-xs font-semibold text-white hover:bg-indigo-500"
            >
              <Merge className="h-4 w-4" />
              Merge ({mergeSelection.length})
            </button>
          ) : null}
        </div>
      </div>

      {/* Filters & Sorting */}
      {ackMut.isError || investigateMut.isError || resolveMut.isError || mergeMut.isError ? (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
          Action failed:{" "}
          {(ackMut.error || investigateMut.error || resolveMut.error || mergeMut.error)?.message ??
            "Request failed"}
        </div>
      ) : null}

      {!routeIncidentId ? (
        <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-800 bg-slate-900/60 p-3">
          <div className="relative min-w-[200px] flex-1">
            <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
            <input
              ref={searchInputRef}
              value={searchQuery}
              onChange={(e) => {
                setPage(0);
                setSearchQuery(e.target.value);
              }}
              placeholder="Search title, summary, or correlation key..."
              className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2 pl-9 pr-3 text-xs text-white focus:border-cyan-500 focus:outline-none"
            />
          </div>

          <div className="flex flex-wrap gap-1.5">
            {ALL_STATUSES.map((st) => (
              <button
                key={st}
                onClick={() => toggleStatus(st)}
                className={`rounded-lg border px-2.5 py-1.5 text-xs font-medium capitalize transition ${
                  statusFilter.includes(st)
                    ? "border-cyan-500/50 bg-cyan-500/15 text-cyan-200"
                    : "border-slate-700 bg-slate-950 text-slate-400 hover:text-white"
                }`}
              >
                {st}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap gap-1.5">
            {ALL_SEVERITIES.map((sev) => (
              <button
                key={sev}
                onClick={() => toggleSeverity(sev)}
                className={`rounded-lg border px-2.5 py-1.5 text-xs font-semibold transition ${
                  severityFilter.includes(sev)
                    ? "border-rose-500/50 bg-rose-500/20 text-rose-200"
                    : "border-slate-700 bg-slate-950 text-slate-400 hover:text-white"
                }`}
              >
                {sev}
              </button>
            ))}
          </div>

          <div className="flex items-center gap-1.5">
            <select
              aria-label="Filter by service"
              value={serviceFilter}
              onChange={(e) => {
                setPage(0);
                setServiceFilter(e.target.value);
              }}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
            >
              <option value="">All Services</option>
              {services.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name} ({s.slug})
                </option>
              ))}
            </select>
            <select
              aria-label="Sort incidents"
              value={sortBy}
              onChange={(e) => setSortBy(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
            >
              <option value="priority_score">Sort: Priority</option>
              <option value="last_alert_at">Sort: Last Alert</option>
              <option value="updated_at">Sort: Last Updated</option>
              <option value="first_triggered_at">Sort: First Triggered</option>
              <option value="alert_count">Sort: Alert Count</option>
              <option value="incident_number">Sort: Number</option>
            </select>
            <button
              type="button"
              onClick={() => setSortOrder((o) => (o === "desc" ? "asc" : "desc"))}
              className="rounded-lg border border-slate-700 bg-slate-950 p-1.5 text-slate-300 hover:text-white"
              title={`Order: ${sortOrder}`}
            >
              <ArrowUpDown className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      ) : null}

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        <div className={`space-y-2.5 xl:col-span-5 ${routeIncidentId ? "hidden xl:block" : ""}`}>
          {isError ? (
            <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-200">
              Failed to load incidents: {error instanceof Error ? error.message : "API error"}{" "}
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
          ) : incidents.length === 0 ? (
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-8 text-center text-sm text-slate-400">
              No incidents match the current filters. Use the{" "}
              <button
                onClick={() => navigate("/simulator")}
                className="text-cyan-400 hover:underline"
              >
                Alert Simulator
              </button>{" "}
              or connect Prometheus Alertmanager.
            </div>
          ) : (
            incidents.map((inc) => {
              const isSelected = activeId === inc.id;
              const isMergeChecked = mergeSelection.includes(inc.id);
              return (
                <div
                  key={inc.id}
                  onClick={() => {
                    setSelectedIncidentId(inc.id);
                    navigate(`/incidents/${inc.id}`);
                  }}
                  className={`cursor-pointer rounded-xl border p-3.5 transition ${
                    isSelected
                      ? "border-cyan-500/60 bg-slate-900 ring-1 ring-cyan-500/30"
                      : "border-slate-800 bg-slate-900/60 hover:border-slate-700"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      {canTriage && inc.status !== "resolved" ? (
                        <input
                          type="checkbox"
                          checked={isMergeChecked}
                          onClick={(e) => e.stopPropagation()}
                          onChange={() =>
                            setMergeSelection((prev) =>
                              isMergeChecked
                                ? prev.filter((x) => x !== inc.id)
                                : [...prev, inc.id],
                            )
                          }
                          className="rounded border-slate-700 bg-slate-950"
                        />
                      ) : null}
                      <span className="tabular-nums font-mono text-xs text-slate-400">
                        #{inc.incident_number}
                      </span>
                      <SeverityBadge severity={inc.severity} />
                      <StatusBadge status={inc.status} />
                      {inc.service_name || inc.service_slug ? (
                        <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-cyan-300">
                          {inc.service_name || inc.service_slug}
                        </span>
                      ) : null}
                      {inc.environment ? (
                        <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                          {inc.environment}
                        </span>
                      ) : null}
                    </div>
                    <span className="tabular-nums text-[11px] text-slate-400">
                      Updated {formatRelativeTime(inc.updated_at || inc.last_alert_at)}
                    </span>
                  </div>

                  <div className="mt-2 font-semibold text-white">{inc.title}</div>
                  {inc.summary ? (
                    <div className="mt-0.5 truncate text-xs text-slate-400">{inc.summary}</div>
                  ) : null}

                  <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400">
                    <div className="flex flex-wrap items-center gap-3 tabular-nums">
                      <span>
                        {inc.firing_alert_count} firing / {inc.alert_count} alerts
                      </span>
                      <span className="text-[11px] text-slate-500">
                        First triggered {formatRelativeTime(inc.first_triggered_at)}
                      </span>
                    </div>

                    <div className="flex items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
                      {canTriage && inc.status === "triggered" ? (
                        <button
                          onClick={() => ackMut.mutate(inc.id)}
                          className="inline-flex min-h-[30px] items-center gap-1 rounded bg-amber-600/20 px-2 py-1 text-[11px] font-medium text-amber-200 hover:bg-amber-600/35"
                        >
                          <ShieldCheck className="h-3 w-3" /> Ack
                        </button>
                      ) : null}
                      {canTriage &&
                      (inc.status === "triggered" || inc.status === "acknowledged") ? (
                        <button
                          onClick={() => investigateMut.mutate(inc.id)}
                          className="inline-flex min-h-[30px] items-center gap-1 rounded bg-cyan-600/20 px-2 py-1 text-[11px] font-medium text-cyan-200 hover:bg-cyan-600/35"
                        >
                          <SearchCode className="h-3 w-3" /> Investigate
                        </button>
                      ) : null}
                      {canTriage && inc.status !== "resolved" ? (
                        <button
                          onClick={() => resolveMut.mutate(inc.id)}
                          className="inline-flex min-h-[30px] items-center gap-1 rounded bg-emerald-600/20 px-2 py-1 text-[11px] font-medium text-emerald-200 hover:bg-emerald-600/35"
                        >
                          <CheckCircle2 className="h-3 w-3" /> Resolve
                        </button>
                      ) : null}
                      <button
                        onClick={() => navigate(`/incidents/${inc.id}`)}
                        title="Open full Incident Details page"
                        className="rounded border border-slate-700 p-1 text-slate-300 hover:text-white"
                      >
                        <ExternalLink className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                </div>
              );
            })
          )}

          {total > PAGE_SIZE ? (
            <div className="flex items-center justify-between pt-2 text-xs text-slate-400">
              <span>
                Page {page + 1} of {totalPages}
              </span>
              <div className="flex gap-2">
                <button
                  disabled={page === 0}
                  onClick={() => setPage((p) => Math.max(0, p - 1))}
                  className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1 disabled:opacity-40"
                >
                  <ChevronLeft className="h-3.5 w-3.5" /> Prev
                </button>
                <button
                  disabled={page + 1 >= totalPages}
                  onClick={() => setPage((p) => p + 1)}
                  className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1 disabled:opacity-40"
                >
                  Next <ChevronRight className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          ) : null}
        </div>

        <div className={`xl:col-span-7 ${!activeId ? "hidden xl:block" : ""}`}>
          {activeId ? (
            <div className="space-y-3">
              {routeIncidentId ? (
                <button
                  onClick={() => navigate("/incidents")}
                  className="inline-flex min-h-[40px] items-center rounded-lg border border-slate-800 bg-slate-900/70 px-3 text-xs font-medium text-cyan-400 hover:text-cyan-300"
                >
                  ← Back to Incident Management
                </button>
              ) : null}
              <IncidentDetailView incidentId={activeId} />
            </div>
          ) : (
            <div className="flex h-72 items-center justify-center rounded-xl border border-dashed border-slate-800 text-sm text-slate-500">
              Select an incident to inspect correlated alerts, root-cause hypotheses, and timeline.
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
