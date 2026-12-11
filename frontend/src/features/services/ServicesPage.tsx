import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { GitBranch, Layers, Pencil, Trash2 } from "lucide-react";

import { fetchOrganizationMembers } from "../../api/organizations";
import {
  createService,
  createServiceDependency,
  deleteService,
  deleteServiceDependency,
  fetchAnalyticsSummary,
  fetchEscalationPolicies,
  fetchServiceDependencies,
  fetchServices,
  fetchTeams,
  updateService,
} from "../../api/operations";
import { SeverityBadge } from "../../components/ui/Badges";
import { isOrgAdminUser, useAuthStore } from "../../stores/authStore";
import type { IncidentSeverity, ServiceItem } from "../../types/api";
import { EscalationPoliciesPanel } from "./EscalationPoliciesPanel";
import { OnCallTeamsPanel } from "./OnCallTeamsPanel";

export function ServicesPage() {
  const queryClient = useQueryClient();
  const user = useAuthStore((s) => s.user);
  const organization = useAuthStore((s) => s.organization);
  const isAdmin = isOrgAdminUser(user, organization);

  const [slug, setSlug] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [severity, setSeverity] = useState<IncidentSeverity>("P2");
  const [ownerTeamId, setOwnerTeamId] = useState("");
  const [escalationPolicyId, setEscalationPolicyId] = useState("");

  const [editingServiceId, setEditingServiceId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editDesc, setEditDesc] = useState("");
  const [editSeverity, setEditSeverity] = useState<IncidentSeverity>("P2");
  const [editOwnerTeamId, setEditOwnerTeamId] = useState("");
  const [editPolicyId, setEditPolicyId] = useState("");
  const [confirmDeleteServiceId, setConfirmDeleteServiceId] = useState<string | null>(null);

  const [srcServiceId, setSrcServiceId] = useState("");
  const [dstServiceId, setDstServiceId] = useState("");
  const [depType, setDepType] = useState<"hard" | "soft">("hard");

  const { data: services = [], isLoading, isError, error, refetch } = useQuery({
    queryKey: ["services"],
    queryFn: fetchServices,
  });
  const { data: teams = [] } = useQuery({ queryKey: ["teams"], queryFn: fetchTeams });
  const { data: policies = [] } = useQuery({
    queryKey: ["escalation-policies"],
    queryFn: fetchEscalationPolicies,
  });
  const { data: orgMembers = [] } = useQuery({
    queryKey: ["organization-members", organization?.id ?? "default"],
    queryFn: fetchOrganizationMembers,
    enabled: isAdmin,
  });
  const { data: dependencies = [] } = useQuery({
    queryKey: ["service-dependencies"],
    queryFn: fetchServiceDependencies,
  });
  const { data: summary } = useQuery({
    queryKey: ["analytics", 24],
    queryFn: () => fetchAnalyticsSummary(24),
  });

  const invalidateCatalog = () => {
    void queryClient.invalidateQueries({ queryKey: ["services"] });
    void queryClient.invalidateQueries({ queryKey: ["analytics"] });
    void queryClient.invalidateQueries({ queryKey: ["service-dependencies"] });
  };

  const createMut = useMutation({
    mutationFn: createService,
    onSuccess: () => {
      setSlug("");
      setName("");
      setDescription("");
      setOwnerTeamId("");
      setEscalationPolicyId("");
      invalidateCatalog();
    },
  });

  const updateMut = useMutation({
    mutationFn: ({
      id,
      payload,
    }: {
      id: string;
      payload: {
        name: string;
        description: string | null;
        default_severity: IncidentSeverity;
        owner_team_id: string | null;
        escalation_policy_id: string | null;
      };
    }) => updateService(id, payload),
    onSuccess: () => {
      setEditingServiceId(null);
      invalidateCatalog();
    },
  });

  const deleteServiceMut = useMutation({
    mutationFn: deleteService,
    onSuccess: () => {
      setConfirmDeleteServiceId(null);
      invalidateCatalog();
    },
  });

  const depMut = useMutation({
    mutationFn: createServiceDependency,
    onSuccess: () => {
      setSrcServiceId("");
      setDstServiceId("");
      setDepType("hard");
      void queryClient.invalidateQueries({ queryKey: ["service-dependencies"] });
    },
  });

  const deleteDepMut = useMutation({
    mutationFn: deleteServiceDependency,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["service-dependencies"] });
    },
  });

  const beginEditService = (svc: ServiceItem) => {
    setEditingServiceId(svc.id);
    setEditName(svc.name);
    setEditDesc(svc.description ?? "");
    setEditSeverity(svc.default_severity);
    setEditOwnerTeamId(svc.owner_team_id ?? "");
    setEditPolicyId(svc.escalation_policy_id ?? "");
  };

  const healthByServiceId = new Map(
    (summary?.service_health ?? []).map((h) => [h.service_id, h]),
  );
  const serviceNameById = new Map(services.map((s) => [s.id, s.slug]));
  const teamNameById = new Map(teams.map((t) => [t.id, t.name]));
  const policyNameById = new Map(policies.map((p) => [p.id, p.name]));

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold text-white">Service Health &amp; Topology</h1>
        <p className="text-xs text-slate-400">
          Real-time health derived from active incidents, correlated alerts, service ownership,
          escalation policies, and dependency graphs.
        </p>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="space-y-5 lg:col-span-2">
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
                const isEditing = editingServiceId === svc.id;
                const teamLabel = svc.owner_team_id
                  ? teamNameById.get(svc.owner_team_id) ?? "Assigned Team"
                  : null;
                const policyLabel = svc.escalation_policy_id
                  ? policyNameById.get(svc.escalation_policy_id) ?? "Linked Policy"
                  : null;

                return (
                  <div
                    key={svc.id}
                    className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs"
                  >
                    {isEditing ? (
                      <form
                        onSubmit={(e) => {
                          e.preventDefault();
                          updateMut.mutate({
                            id: svc.id,
                            payload: {
                              name: editName.trim(),
                              description: editDesc.trim() || null,
                              default_severity: editSeverity,
                              owner_team_id: editOwnerTeamId || null,
                              escalation_policy_id: editPolicyId || null,
                            },
                          });
                        }}
                        className="space-y-2"
                      >
                        <div className="font-mono text-[11px] text-cyan-300">{svc.slug}</div>
                        <input
                          required
                          minLength={2}
                          value={editName}
                          onChange={(e) => setEditName(e.target.value)}
                          aria-label={`Edit name for ${svc.slug}`}
                          className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                        />
                        <input
                          value={editDesc}
                          onChange={(e) => setEditDesc(e.target.value)}
                          placeholder="Service description"
                          aria-label={`Edit description for ${svc.slug}`}
                          className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                        />
                        <select
                          aria-label={`Edit severity for ${svc.slug}`}
                          value={editSeverity}
                          onChange={(e) => setEditSeverity(e.target.value as IncidentSeverity)}
                          className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                        >
                          <option value="P1">Default P1</option>
                          <option value="P2">Default P2</option>
                          <option value="P3">Default P3</option>
                          <option value="P4">Default P4</option>
                        </select>
                        <select
                          aria-label={`Edit owner team for ${svc.slug}`}
                          value={editOwnerTeamId}
                          onChange={(e) => setEditOwnerTeamId(e.target.value)}
                          className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                        >
                          <option value="">Owner team: Unassigned</option>
                          {teams.map((t) => (
                            <option key={t.id} value={t.id}>
                              Team: {t.name}
                            </option>
                          ))}
                        </select>
                        <select
                          aria-label={`Edit escalation policy for ${svc.slug}`}
                          value={editPolicyId}
                          onChange={(e) => setEditPolicyId(e.target.value)}
                          className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                        >
                          <option value="">Escalation policy: None</option>
                          {policies.map((p) => (
                            <option key={p.id} value={p.id}>
                              Policy: {p.name}
                            </option>
                          ))}
                        </select>
                        {updateMut.isError ? (
                          <div className="text-rose-300">{updateMut.error.message}</div>
                        ) : null}
                        <div className="flex gap-2 pt-1">
                          <button
                            type="submit"
                            disabled={updateMut.isPending}
                            className="rounded bg-cyan-600 px-3 py-1 font-semibold text-white hover:bg-cyan-500"
                          >
                            Save Service
                          </button>
                          <button
                            type="button"
                            onClick={() => setEditingServiceId(null)}
                            className="rounded border border-slate-700 px-3 py-1 text-slate-300 hover:bg-slate-800"
                          >
                            Cancel
                          </button>
                        </div>
                      </form>
                    ) : (
                      <>
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-sm font-semibold text-white">{svc.name}</span>
                          <div className="flex items-center gap-1.5">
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
                            {isAdmin ? (
                              <>
                                <button
                                  type="button"
                                  aria-label={`Edit service ${svc.slug}`}
                                  onClick={() => beginEditService(svc)}
                                  className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-cyan-300"
                                >
                                  <Pencil className="h-3.5 w-3.5" />
                                </button>
                                {confirmDeleteServiceId === svc.id ? (
                                  <button
                                    type="button"
                                    aria-label={`Confirm delete service ${svc.slug}`}
                                    disabled={deleteServiceMut.isPending}
                                    onClick={() => deleteServiceMut.mutate(svc.id)}
                                    className="rounded bg-rose-600 px-2 py-0.5 text-[10px] font-semibold text-white hover:bg-rose-500"
                                  >
                                    Confirm
                                  </button>
                                ) : (
                                  <button
                                    type="button"
                                    aria-label={`Delete service ${svc.slug}`}
                                    onClick={() => setConfirmDeleteServiceId(svc.id)}
                                    className="rounded p-1 text-slate-400 hover:bg-rose-500/15 hover:text-rose-300"
                                  >
                                    <Trash2 className="h-3.5 w-3.5" />
                                  </button>
                                )}
                              </>
                            ) : null}
                          </div>
                        </div>

                        {svc.description ? (
                          <p className="mt-1 text-[11px] text-slate-400">{svc.description}</p>
                        ) : null}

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

                        <div className="mt-2.5 flex flex-wrap gap-1.5 text-[10px]">
                          <span className="rounded bg-slate-800/80 px-2 py-0.5 text-slate-300">
                            Team: {teamLabel ?? "Unassigned"}
                          </span>
                          <span
                            className={`rounded px-2 py-0.5 ${
                              policyLabel
                                ? "bg-indigo-500/15 text-indigo-200"
                                : "bg-slate-800/80 text-slate-400"
                            }`}
                          >
                            Escalation: {policyLabel ?? "None"}
                          </span>
                        </div>

                        <div className="mt-2.5 flex flex-wrap gap-4 text-[11px] text-slate-400 tabular-nums">
                          <span>{h?.open_incidents ?? 0} open incidents</span>
                          <span>{h?.firing_alerts ?? 0} active alerts</span>
                          <span>Default: {svc.default_severity}</span>
                        </div>
                        {deleteServiceMut.isError && confirmDeleteServiceId === svc.id ? (
                          <div className="mt-2 text-rose-300">{deleteServiceMut.error.message}</div>
                        ) : null}
                      </>
                    )}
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
                {dependencies.map((d) => {
                  const srcSlug = serviceNameById.get(d.service_id) ?? d.service_id;
                  const dstSlug =
                    serviceNameById.get(d.depends_on_service_id) ?? d.depends_on_service_id;
                  return (
                    <div
                      key={d.id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-950 px-3 py-2 font-mono"
                    >
                      <span>
                        <span className="text-cyan-300">{srcSlug}</span>
                        <span className="mx-2 text-slate-500">depends on →</span>
                        <span className="text-amber-300">{dstSlug}</span>
                      </span>
                      <div className="flex items-center gap-2">
                        <span className="rounded bg-slate-800 px-2 py-0.5 text-[10px] uppercase text-slate-300">
                          {d.dependency_type}
                        </span>
                        {isAdmin ? (
                          <button
                            type="button"
                            aria-label={`Remove dependency ${srcSlug} to ${dstSlug}`}
                            disabled={deleteDepMut.isPending}
                            onClick={() => deleteDepMut.mutate(d.id)}
                            className="rounded p-1 text-slate-400 hover:bg-rose-500/15 hover:text-rose-300 disabled:opacity-50"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        ) : null}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
            {deleteDepMut.isError ? (
              <div className="mt-2 text-rose-300">{deleteDepMut.error.message}</div>
            ) : null}

            {isAdmin && services.length >= 2 ? (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (!srcServiceId || !dstServiceId || srcServiceId === dstServiceId) return;
                  depMut.mutate({
                    service_id: srcServiceId,
                    depends_on_service_id: dstServiceId,
                    dependency_type: depType,
                  });
                }}
                className="mt-4 flex flex-wrap gap-2"
              >
                <select
                  aria-label="Dependency source service"
                  value={srcServiceId}
                  onChange={(e) => {
                    const next = e.target.value;
                    setSrcServiceId(next);
                    if (next === dstServiceId) setDstServiceId("");
                  }}
                  className="min-w-[130px] flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
                >
                  <option value="">Service...</option>
                  {services.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.slug}
                    </option>
                  ))}
                </select>
                <select
                  aria-label="Dependency target service"
                  value={dstServiceId}
                  onChange={(e) => setDstServiceId(e.target.value)}
                  className="min-w-[130px] flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
                >
                  <option value="">Depends on...</option>
                  {services
                    .filter((s) => s.id !== srcServiceId)
                    .map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.slug}
                      </option>
                    ))}
                </select>
                <select
                  aria-label="Dependency type"
                  value={depType}
                  onChange={(e) => setDepType(e.target.value as "hard" | "soft")}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
                >
                  <option value="hard">hard</option>
                  <option value="soft">soft</option>
                </select>
                <button
                  type="submit"
                  disabled={depMut.isPending || !srcServiceId || !dstServiceId}
                  className="rounded-lg bg-cyan-600 px-3 py-2 font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
                >
                  Link Edge
                </button>
                {depMut.isError ? (
                  <div className="w-full text-rose-300">{depMut.error.message}</div>
                ) : null}
              </form>
            ) : null}
          </div>

          <EscalationPoliciesPanel
            policies={policies}
            services={services}
            teams={teams}
            orgMembers={orgMembers}
            isAdmin={isAdmin}
          />
        </div>

        <div className="space-y-4">
          <OnCallTeamsPanel
            teams={teams}
            services={services}
            orgMembers={orgMembers}
            isAdmin={isAdmin}
          />

          {isAdmin ? (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                createMut.mutate({
                  slug,
                  name,
                  description: description.trim() || undefined,
                  default_severity: severity,
                  owner_team_id: ownerTeamId || null,
                  escalation_policy_id: escalationPolicyId || null,
                });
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
              <input
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="Service summary (optional)"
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
              <select
                aria-label="New service owner team"
                value={ownerTeamId}
                onChange={(e) => setOwnerTeamId(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              >
                <option value="">Owner team (optional)...</option>
                {teams.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}
                  </option>
                ))}
              </select>
              <select
                aria-label="New service escalation policy"
                value={escalationPolicyId}
                onChange={(e) => setEscalationPolicyId(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              >
                <option value="">Escalation policy (optional)...</option>
                {policies.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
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
