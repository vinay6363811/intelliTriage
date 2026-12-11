import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { GitBranch, Layers, Users } from "lucide-react";

import {
  createService,
  createServiceDependency,
  fetchAnalyticsSummary,
  fetchServiceDependencies,
  fetchServices,
  fetchTeams,
} from "../../api/operations";
import { SeverityBadge } from "../../components/ui/Badges";
import { useAuthStore } from "../../stores/authStore";
import type { IncidentSeverity } from "../../types/api";

export function ServicesPage() {
  const queryClient = useQueryClient();
  const isAdmin = useAuthStore((s) => s.user?.role === "admin");

  const [slug, setSlug] = useState("");
  const [name, setName] = useState("");
  const [severity, setSeverity] = useState<IncidentSeverity>("P2");

  const [srcServiceId, setSrcServiceId] = useState("");
  const [dstServiceId, setDstServiceId] = useState("");

  const { data: services = [], isLoading, isError, error, refetch } = useQuery({
    queryKey: ["services"],
    queryFn: fetchServices,
  });
  const { data: teams = [] } = useQuery({ queryKey: ["teams"], queryFn: fetchTeams });
  const { data: dependencies = [] } = useQuery({
    queryKey: ["service-dependencies"],
    queryFn: fetchServiceDependencies,
  });
  const { data: summary } = useQuery({
    queryKey: ["analytics", 24],
    queryFn: () => fetchAnalyticsSummary(24),
  });

  const createMut = useMutation({
    mutationFn: createService,
    onSuccess: () => {
      setSlug("");
      setName("");
      void queryClient.invalidateQueries({ queryKey: ["services"] });
      void queryClient.invalidateQueries({ queryKey: ["analytics"] });
    },
  });

  const depMut = useMutation({
    mutationFn: createServiceDependency,
    onSuccess: () => {
      setSrcServiceId("");
      setDstServiceId("");
      void queryClient.invalidateQueries({ queryKey: ["service-dependencies"] });
    },
  });

  const healthByServiceId = new Map(
    (summary?.service_health ?? []).map((h) => [h.service_id, h]),
  );
  const serviceNameById = new Map(services.map((s) => [s.id, s.slug]));

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold text-white">Service Health &amp; Topology</h1>
        <p className="text-xs text-slate-400">
          Real-time health derived from active incidents, correlated alerts, and service dependencies.
        </p>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <div className="flex items-center gap-2 text-sm font-semibold text-white">
            <Layers className="h-4 w-4 text-cyan-400" /> Registered Services ({services.length})
          </div>

          {isError ? (
            <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-200">
              Failed to load services:{" "}
              {error instanceof Error ? error.message : "Backend API unreachable"}{" "}
              <button onClick={() => void refetch()} className="ml-2 underline">
                Retry
              </button>
            </div>
          ) : isLoading ? (
            <div className="text-xs text-slate-400">Loading services...</div>
          ) : services.length === 0 ? (
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-6 text-center text-xs text-slate-400">
              No services registered yet.
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              {services.map((svc) => {
                const h = healthByServiceId.get(svc.id);
                const status = h?.health_status ?? "healthy";
                const envs = h?.environments ?? [];
                const highestSev = h?.highest_severity ?? null;
                return (
                  <div
                    key={svc.id}
                    className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-sm font-semibold text-white">{svc.name}</span>
                      <span
                        className={`rounded-full px-2.5 py-0.5 font-semibold capitalize ${
                          status === "critical"
                            ? "bg-rose-500/20 text-rose-300"
                            : status === "degraded"
                              ? "bg-amber-500/20 text-amber-300"
                              : "bg-emerald-500/15 text-emerald-300"
                        }`}
                      >
                        {status}
                      </span>
                    </div>
                    <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-mono text-cyan-300">{svc.slug}</span>
                        {envs.map((env) => (
                          <span
                            key={env}
                            className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300"
                          >
                            {env}
                          </span>
                        ))}
                      </div>
                      <div className="flex items-center gap-1.5">
                        <span className="text-[10px] text-slate-500">Highest:</span>
                        {highestSev ? (
                          <SeverityBadge severity={highestSev} />
                        ) : (
                          <span className="font-mono text-[11px] text-slate-400">None</span>
                        )}
                      </div>
                    </div>
                    <div className="mt-3 flex flex-wrap gap-4 text-[11px] text-slate-400 tabular-nums">
                      <span>{h?.open_incidents ?? 0} open incidents</span>
                      <span>{h?.firing_alerts ?? 0} active alerts</span>
                      <span>Default: {svc.default_severity}</span>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {/* Service Dependencies */}
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
            <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
              <GitBranch className="h-4 w-4 text-cyan-400" />
              Service Dependencies ({dependencies.length})
            </div>
            {dependencies.length === 0 ? (
              <div className="text-slate-500">
                No dependency edges configured yet. Adding edges lets IntelliTriage correlate cascading outages across services.
              </div>
            ) : (
              <div className="space-y-1.5">
                {dependencies.map((d) => (
                  <div
                    key={d.id}
                    className="flex items-center justify-between rounded-lg bg-slate-950 px-3 py-2 font-mono"
                  >
                    <span>
                      <span className="text-cyan-300">{serviceNameById.get(d.service_id) ?? d.service_id}</span>
                      <span className="mx-2 text-slate-500">depends on →</span>
                      <span className="text-amber-300">
                        {serviceNameById.get(d.depends_on_service_id) ?? d.depends_on_service_id}
                      </span>
                    </span>
                    <span className="rounded bg-slate-800 px-2 py-0.5 text-[10px] uppercase text-slate-300">
                      {d.dependency_type}
                    </span>
                  </div>
                ))}
              </div>
            )}

            {isAdmin && services.length >= 2 ? (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (!srcServiceId || !dstServiceId) return;
                  depMut.mutate({
                    service_id: srcServiceId,
                    depends_on_service_id: dstServiceId,
                    dependency_type: "hard",
                  });
                }}
                className="mt-4 flex flex-wrap gap-2"
              >
                <select
                  value={srcServiceId}
                  onChange={(e) => setSrcServiceId(e.target.value)}
                  className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
                >
                  <option value="">Service...</option>
                  {services.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.slug}
                    </option>
                  ))}
                </select>
                <select
                  value={dstServiceId}
                  onChange={(e) => setDstServiceId(e.target.value)}
                  className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
                >
                  <option value="">Depends on...</option>
                  {services.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.slug}
                    </option>
                  ))}
                </select>
                <button
                  type="submit"
                  disabled={depMut.isPending}
                  className="rounded-lg bg-cyan-600 px-3 py-2 font-semibold text-white hover:bg-cyan-500"
                >
                  Link Edge
                </button>
                {depMut.isError ? (
                  <div className="w-full text-rose-300">{depMut.error.message}</div>
                ) : null}
              </form>
            ) : null}
          </div>
        </div>

        <div className="space-y-4">
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
              <Users className="h-4 w-4 text-cyan-400" /> On-Call Teams
            </div>
            <div className="space-y-2 text-xs">
              {teams.map((t) => (
                <div key={t.id} className="rounded-lg border border-slate-800 bg-slate-950 p-3">
                  <div className="font-semibold text-white">{t.name}</div>
                  <div className="text-slate-400">{t.description || t.slug}</div>
                </div>
              ))}
            </div>
          </div>

          {isAdmin ? (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                createMut.mutate({ slug, name, default_severity: severity });
              }}
              className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs"
            >
              <div className="text-sm font-semibold text-white">Register Service</div>
              <input
                required
                value={slug}
                onChange={(e) => setSlug(e.target.value.toLowerCase())}
                placeholder="slug (e.g. billing-api)"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
              <input
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Display Name"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
              <select
                value={severity}
                onChange={(e) => setSeverity(e.target.value as IncidentSeverity)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              >
                <option value="P1">Default P1</option>
                <option value="P2">Default P2</option>
                <option value="P3">Default P3</option>
                <option value="P4">Default P4</option>
              </select>
              {createMut.isError ? (
                <div className="text-rose-300">{createMut.error.message}</div>
              ) : null}
              <button
                type="submit"
                disabled={createMut.isPending}
                className="w-full rounded-lg bg-cyan-600 py-2 font-semibold text-white hover:bg-cyan-500"
              >
                Add Service
              </button>
            </form>
          ) : null}
        </div>
      </div>
    </div>
  );
}
