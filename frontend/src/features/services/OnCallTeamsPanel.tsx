import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, Pencil, Plus, Trash2, UserMinus, UserPlus, Users } from "lucide-react";

import { addTeamMember, createTeam, deleteTeam, fetchTeamMembers, removeTeamMember, updateTeam } from "../../api/operations";
import type { OrganizationMember, ServiceItem, TeamItem } from "../../types/api";

interface OnCallTeamsPanelProps {
  teams: TeamItem[];
  services: ServiceItem[];
  orgMembers: OrganizationMember[];
  isAdmin: boolean;
}

function TeamRosterSection({
  team,
  services,
  orgMembers,
  isAdmin,
}: {
  team: TeamItem;
  services: ServiceItem[];
  orgMembers: OrganizationMember[];
  isAdmin: boolean;
}) {
  const queryClient = useQueryClient();
  const [selectedUserId, setSelectedUserId] = useState("");
  const [selectedRole, setSelectedRole] = useState<"member" | "lead">("member");

  const {
    data: roster = [],
    isLoading,
    isError,
    error,
  } = useQuery({
    queryKey: ["team-members", team.id],
    queryFn: () => fetchTeamMembers(team.id),
  });

  const addMemberMut = useMutation({
    mutationFn: (payload: { user_id: string; team_role: "lead" | "member" }) =>
      addTeamMember(team.id, payload),
    onSuccess: () => {
      setSelectedUserId("");
      setSelectedRole("member");
      void queryClient.invalidateQueries({ queryKey: ["team-members", team.id] });
    },
  });

  const removeMemberMut = useMutation({
    mutationFn: (userId: string) => removeTeamMember(team.id, userId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["team-members", team.id] });
    },
  });

  const ownedServices = services.filter((s) => s.owner_team_id === team.id);
  const existingUserIds = new Set(roster.map((m) => m.user_id));
  const availableOrgMembers = orgMembers.filter(
    (m) => m.is_active && m.user_is_active && !existingUserIds.has(m.user_id),
  );

  return (
    <div className="mt-3 space-y-2.5 border-t border-slate-800 pt-2.5 text-[11px]">
      <div className="flex flex-wrap items-center gap-1.5 text-slate-400">
        <span className="font-medium text-slate-300">Owned Services:</span>
        {ownedServices.length > 0 ? (
          ownedServices.map((s) => (
            <span
              key={s.id}
              className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300"
            >
              {s.slug}
            </span>
          ))
        ) : (
          <span className="text-slate-500">None assigned</span>
        )}
      </div>

      {isLoading ? (
        <div className="text-slate-400">Loading roster...</div>
      ) : isError ? (
        <div className="text-rose-300">
          {error instanceof Error ? error.message : "Failed to load team roster"}
        </div>
      ) : roster.length === 0 ? (
        <div className="text-slate-500">No responders assigned to this on-call roster yet.</div>
      ) : (
        <div className="space-y-1.5">
          {roster.map((member) => (
            <div
              key={member.user_id}
              className="flex flex-wrap items-center justify-between gap-2 rounded bg-slate-900/90 px-2.5 py-1.5"
            >
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-medium text-white">{member.full_name}</span>
                  <span
                    className={`rounded px-1.5 py-0.5 font-mono text-[10px] uppercase ${
                      member.team_role === "lead"
                        ? "bg-amber-500/20 text-amber-300"
                        : "bg-slate-800 text-slate-300"
                    }`}
                  >
                    {member.team_role}
                  </span>
                  {member.org_role ? (
                    <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                      {member.org_role}
                    </span>
                  ) : null}
                </div>
                <div className="truncate font-mono text-[10px] text-slate-400">{member.email}</div>
              </div>
              {isAdmin ? (
                <button
                  type="button"
                  aria-label={`Remove ${member.full_name} from ${team.name}`}
                  disabled={removeMemberMut.isPending}
                  onClick={() => removeMemberMut.mutate(member.user_id)}
                  className="inline-flex items-center gap-1 rounded border border-rose-500/30 px-2 py-1 text-[10px] text-rose-300 hover:bg-rose-500/15 disabled:opacity-50"
                >
                  <UserMinus className="h-3 w-3" />
                  Remove
                </button>
              ) : null}
            </div>
          ))}
        </div>
      )}

      {addMemberMut.isError ? (
        <div className="text-rose-300">{addMemberMut.error.message}</div>
      ) : null}
      {removeMemberMut.isError ? (
        <div className="text-rose-300">{removeMemberMut.error.message}</div>
      ) : null}

      {isAdmin ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (!selectedUserId) return;
            addMemberMut.mutate({ user_id: selectedUserId, team_role: selectedRole });
          }}
          className="flex flex-wrap gap-1.5 pt-1"
        >
          <select
            aria-label={`Select user for ${team.name}`}
            value={selectedUserId}
            onChange={(e) => setSelectedUserId(e.target.value)}
            className="min-w-[140px] flex-1 rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-white"
          >
            <option value="">
              {availableOrgMembers.length > 0 ? "Select member..." : "No available org members"}
            </option>
            {availableOrgMembers.map((m) => (
              <option key={m.user_id} value={m.user_id}>
                {m.full_name} ({m.role})
              </option>
            ))}
          </select>
          <select
            aria-label={`Team role for ${team.name}`}
            value={selectedRole}
            onChange={(e) => setSelectedRole(e.target.value as "member" | "lead")}
            className="rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-white"
          >
            <option value="member">member</option>
            <option value="lead">lead</option>
          </select>
          <button
            type="submit"
            disabled={!selectedUserId || addMemberMut.isPending}
            className="inline-flex items-center gap-1 rounded bg-cyan-600 px-2.5 py-1.5 font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
          >
            <UserPlus className="h-3 w-3" />
            Add
          </button>
        </form>
      ) : null}
    </div>
  );
}

export function OnCallTeamsPanel({
  teams,
  services,
  orgMembers,
  isAdmin,
}: OnCallTeamsPanelProps) {
  const queryClient = useQueryClient();
  const [expandedTeamId, setExpandedTeamId] = useState<string | null>(null);
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [teamName, setTeamName] = useState("");
  const [teamSlug, setTeamSlug] = useState("");
  const [teamDesc, setTeamDesc] = useState("");

  const [editingTeamId, setEditingTeamId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editDesc, setEditDesc] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const invalidateTeams = () => {
    void queryClient.invalidateQueries({ queryKey: ["teams"] });
    void queryClient.invalidateQueries({ queryKey: ["services"] });
    void queryClient.invalidateQueries({ queryKey: ["escalation-policies"] });
  };

  const createTeamMut = useMutation({
    mutationFn: createTeam,
    onSuccess: (created) => {
      setTeamName("");
      setTeamSlug("");
      setTeamDesc("");
      setShowCreateForm(false);
      setExpandedTeamId(created.id);
      invalidateTeams();
    },
  });

  const updateTeamMut = useMutation({
    mutationFn: ({ id, name, description }: { id: string; name: string; description: string }) =>
      updateTeam(id, { name, description: description.trim() || null }),
    onSuccess: () => {
      setEditingTeamId(null);
      invalidateTeams();
    },
  });

  const deleteTeamMut = useMutation({
    mutationFn: deleteTeam,
    onSuccess: (_data, deletedId) => {
      if (expandedTeamId === deletedId) setExpandedTeamId(null);
      setConfirmDeleteId(null);
      invalidateTeams();
    },
  });

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-sm font-semibold text-white">
          <Users className="h-4 w-4 text-cyan-400" /> On-Call Teams ({teams.length})
        </div>
        {isAdmin ? (
          <button
            type="button"
            onClick={() => setShowCreateForm((v) => !v)}
            className="inline-flex items-center gap-1 rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-2.5 py-1 text-[11px] font-semibold text-cyan-200 hover:bg-cyan-500/20"
          >
            <Plus className="h-3.5 w-3.5" />
            {showCreateForm ? "Cancel" : "New Team"}
          </button>
        ) : null}
      </div>

      {isAdmin && showCreateForm ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            createTeamMut.mutate({
              name: teamName.trim(),
              slug: teamSlug.trim().toLowerCase(),
              description: teamDesc.trim() || undefined,
            });
          }}
          className="mb-3 space-y-2 rounded-lg border border-slate-800 bg-slate-950 p-3"
        >
          <input
            required
            minLength={2}
            value={teamName}
            onChange={(e) => {
              const val = e.target.value;
              setTeamName(val);
              if (!teamSlug) {
                setTeamSlug(
                  val
                    .toLowerCase()
                    .replace(/[^a-z0-9]+/g, "-")
                    .replace(/^-|-$/g, ""),
                );
              }
            }}
            placeholder="Team name (e.g. Core Payments SRE)"
            className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
          />
          <input
            required
            pattern="^[a-z0-9-]+$"
            minLength={2}
            value={teamSlug}
            onChange={(e) => setTeamSlug(e.target.value.toLowerCase())}
            placeholder="team-slug (e.g. core-payments)"
            className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-white"
          />
          <input
            value={teamDesc}
            onChange={(e) => setTeamDesc(e.target.value)}
            placeholder="Responsibility scope (optional)"
            className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
          />
          {createTeamMut.isError ? (
            <div className="text-rose-300">{createTeamMut.error.message}</div>
          ) : null}
          <button
            type="submit"
            disabled={createTeamMut.isPending}
            className="w-full rounded bg-cyan-600 py-1.5 font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
          >
            {createTeamMut.isPending ? "Creating..." : "Create Team"}
          </button>
        </form>
      ) : null}

      {teams.length === 0 ? (
        <div className="text-slate-500">No on-call teams configured yet.</div>
      ) : (
        <div className="space-y-2">
          {teams.map((t) => {
            const isExpanded = expandedTeamId === t.id;
            const isEditing = editingTeamId === t.id;
            const ownedCount = services.filter((s) => s.owner_team_id === t.id).length;
            return (
              <div key={t.id} className="rounded-lg border border-slate-800 bg-slate-950 p-3">
                {isEditing ? (
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      updateTeamMut.mutate({
                        id: t.id,
                        name: editName.trim(),
                        description: editDesc,
                      });
                    }}
                    className="space-y-2"
                  >
                    <input
                      required
                      minLength={2}
                      value={editName}
                      onChange={(e) => setEditName(e.target.value)}
                      aria-label={`Edit team name for ${t.slug}`}
                      className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                    />
                    <input
                      value={editDesc}
                      onChange={(e) => setEditDesc(e.target.value)}
                      placeholder="Team description"
                      aria-label={`Edit team description for ${t.slug}`}
                      className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                    />
                    {updateTeamMut.isError ? (
                      <div className="text-rose-300">{updateTeamMut.error.message}</div>
                    ) : null}
                    <div className="flex gap-2">
                      <button
                        type="submit"
                        disabled={updateTeamMut.isPending}
                        className="rounded bg-cyan-600 px-2.5 py-1 font-semibold text-white hover:bg-cyan-500"
                      >
                        Save Team
                      </button>
                      <button
                        type="button"
                        onClick={() => setEditingTeamId(null)}
                        className="rounded border border-slate-700 px-2.5 py-1 text-slate-300 hover:bg-slate-800"
                      >
                        Cancel
                      </button>
                    </div>
                  </form>
                ) : (
                  <div className="flex items-start justify-between gap-2">
                    <button
                      type="button"
                      aria-expanded={isExpanded}
                      onClick={() => setExpandedTeamId(isExpanded ? null : t.id)}
                      className="flex flex-1 items-start gap-1.5 text-left"
                    >
                      {isExpanded ? (
                        <ChevronDown className="mt-0.5 h-3.5 w-3.5 shrink-0 text-cyan-400" />
                      ) : (
                        <ChevronRight className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-400" />
                      )}
                      <div>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-semibold text-white">{t.name}</span>
                          <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                            {ownedCount} svc
                          </span>
                        </div>
                        <div className="text-slate-400">{t.description || t.slug}</div>
                      </div>
                    </button>

                    {isAdmin ? (
                      <div className="flex items-center gap-1">
                        <button
                          type="button"
                          aria-label={`Edit team ${t.name}`}
                          onClick={() => {
                            setEditingTeamId(t.id);
                            setEditName(t.name);
                            setEditDesc(t.description ?? "");
                          }}
                          className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-cyan-300"
                        >
                          <Pencil className="h-3.5 w-3.5" />
                        </button>
                        {confirmDeleteId === t.id ? (
                          <button
                            type="button"
                            aria-label={`Confirm delete team ${t.name}`}
                            disabled={deleteTeamMut.isPending}
                            onClick={() => deleteTeamMut.mutate(t.id)}
                            className="rounded bg-rose-600 px-2 py-0.5 text-[10px] font-semibold text-white hover:bg-rose-500"
                          >
                            Confirm
                          </button>
                        ) : (
                          <button
                            type="button"
                            aria-label={`Delete team ${t.name}`}
                            onClick={() => setConfirmDeleteId(t.id)}
                            className="rounded p-1 text-slate-400 hover:bg-rose-500/15 hover:text-rose-300"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        )}
                      </div>
                    ) : null}
                  </div>
                )}

                {deleteTeamMut.isError && confirmDeleteId === t.id ? (
                  <div className="mt-2 text-rose-300">{deleteTeamMut.error.message}</div>
                ) : null}

                {isExpanded ? (
                  <TeamRosterSection
                    team={t}
                    services={services}
                    orgMembers={orgMembers}
                    isAdmin={isAdmin}
                  />
                ) : null}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
