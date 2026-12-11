import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { BellRing, Pencil, Plus, Trash2 } from "lucide-react";

import {
  createEscalationPolicy,
  deleteEscalationPolicy,
  updateEscalationPolicy,
} from "../../api/operations";
import type {
  EscalationPolicyItem,
  EscalationStepInput,
  EscalationTargetType,
  OrganizationMember,
  ServiceItem,
  TeamItem,
} from "../../types/api";

interface EscalationPoliciesPanelProps {
  policies: EscalationPolicyItem[];
  services: ServiceItem[];
  teams: TeamItem[];
  orgMembers: OrganizationMember[];
  isAdmin: boolean;
}

function formatStepTarget(
  targetType: EscalationTargetType,
  targetId: string | null,
  teams: TeamItem[],
  orgMembers: OrganizationMember[],
): string {
  if (targetType === "all_responders") {
    return "All Active Responders";
  }
  if (targetType === "team") {
    const team = teams.find((t) => t.id === targetId);
    return team ? `Team: ${team.name}` : `Team (${targetId ?? "unassigned"})`;
  }
  const member = orgMembers.find((m) => m.user_id === targetId);
  return member ? `User: ${member.full_name}` : `User (${targetId ?? "unassigned"})`;
}

export function EscalationPoliciesPanel({
  policies,
  services,
  teams,
  orgMembers,
  isAdmin,
}: EscalationPoliciesPanelProps) {
  const queryClient = useQueryClient();
  const [editorOpen, setEditorOpen] = useState(false);
  const [editingPolicyId, setEditingPolicyId] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [steps, setSteps] = useState<EscalationStepInput[]>([
    { step_order: 1, delay_minutes: 0, target_type: "all_responders", target_id: null },
  ]);
  const [validationError, setValidationError] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const activeMembers = orgMembers.filter((m) => m.is_active && m.user_is_active);

  const resetForm = () => {
    setEditorOpen(false);
    setEditingPolicyId(null);
    setName("");
    setDescription("");
    setSteps([
      {
        step_order: 1,
        delay_minutes: 0,
        target_type: teams.length > 0 ? "team" : "all_responders",
        target_id: teams.length > 0 ? teams[0].id : null,
      },
    ]);
    setValidationError(null);
  };

  const openEdit = (policy: EscalationPolicyItem) => {
    setEditingPolicyId(policy.id);
    setName(policy.name);
    setDescription(policy.description ?? "");
    setSteps(
      policy.steps.length > 0
        ? policy.steps
            .slice()
            .sort((a, b) => a.step_order - b.step_order)
            .map((s, idx) => ({
              step_order: idx + 1,
              delay_minutes: s.delay_minutes,
              target_type: s.target_type,
              target_id: s.target_type === "all_responders" ? null : s.target_id,
            }))
        : [{ step_order: 1, delay_minutes: 0, target_type: "all_responders", target_id: null }],
    );
    setValidationError(null);
    setEditorOpen(true);
  };

  const invalidatePolicies = () => {
    void queryClient.invalidateQueries({ queryKey: ["escalation-policies"] });
    void queryClient.invalidateQueries({ queryKey: ["services"] });
  };

  const createMut = useMutation({
    mutationFn: createEscalationPolicy,
    onSuccess: () => {
      resetForm();
      invalidatePolicies();
    },
  });

  const updateMut = useMutation({
    mutationFn: ({
      id,
      payload,
    }: {
      id: string;
      payload: { name: string; description: string | null; steps: EscalationStepInput[] };
    }) => updateEscalationPolicy(id, payload),
    onSuccess: () => {
      resetForm();
      invalidatePolicies();
    },
  });

  const deleteMut = useMutation({
    mutationFn: deleteEscalationPolicy,
    onSuccess: () => {
      setConfirmDeleteId(null);
      invalidatePolicies();
    },
  });

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setValidationError(null);

    if (steps.length === 0) {
      setValidationError("At least one escalation step is required.");
      return;
    }

    const normalizedSteps: EscalationStepInput[] = [];
    for (let idx = 0; idx < steps.length; idx++) {
      const s = steps[idx];
      if ((s.target_type === "team" || s.target_type === "user") && !s.target_id) {
        setValidationError(`Step ${idx + 1} requires a valid ${s.target_type} target.`);
        return;
      }
      normalizedSteps.push({
        step_order: idx + 1,
        delay_minutes: Math.max(0, Number(s.delay_minutes) || 0),
        target_type: s.target_type,
        target_id: s.target_type === "all_responders" ? null : (s.target_id ?? null),
      });
    }

    if (editingPolicyId) {
      updateMut.mutate({
        id: editingPolicyId,
        payload: {
          name: name.trim(),
          description: description.trim() || null,
          steps: normalizedSteps,
        },
      });
    } else {
      createMut.mutate({
        name: name.trim(),
        description: description.trim() || null,
        steps: normalizedSteps,
      });
    }
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-sm font-semibold text-white">
          <BellRing className="h-4 w-4 text-cyan-400" />
          Escalation Policies ({policies.length})
        </div>
        {isAdmin ? (
          <button
            type="button"
            onClick={() => {
              if (editorOpen) {
                resetForm();
              } else {
                setEditingPolicyId(null);
                setName("");
                setDescription("");
                setSteps([
                  {
                    step_order: 1,
                    delay_minutes: 0,
                    target_type: teams.length > 0 ? "team" : "all_responders",
                    target_id: teams.length > 0 ? teams[0].id : null,
                  },
                ]);
                setValidationError(null);
                setEditorOpen(true);
              }
            }}
            className="inline-flex items-center gap-1 rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-2.5 py-1 text-[11px] font-semibold text-cyan-200 hover:bg-cyan-500/20"
          >
            <Plus className="h-3.5 w-3.5" />
            {editorOpen ? "Cancel" : "New Policy"}
          </button>
        ) : null}
      </div>

      {isAdmin && editorOpen ? (
        <form
          onSubmit={handleSubmit}
          className="mb-4 space-y-3 rounded-lg border border-slate-800 bg-slate-950 p-3.5"
        >
          <div className="font-semibold text-white">
            {editingPolicyId ? "Edit Escalation Policy" : "Create Escalation Policy"}
          </div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <input
              required
              minLength={2}
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Policy name (e.g. Critical Checkout P1)"
              className="rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
            />
            <input
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Policy description (optional)"
              className="rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
            />
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="font-medium text-slate-300">Ordered Escalation Steps</span>
              <button
                type="button"
                onClick={() =>
                  setSteps((prev) => [
                    ...prev,
                    {
                      step_order: prev.length + 1,
                      delay_minutes: 15,
                      target_type: "all_responders",
                      target_id: null,
                    },
                  ])
                }
                disabled={steps.length >= 10}
                className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-1 text-[11px] text-cyan-300 hover:bg-slate-800 disabled:opacity-50"
              >
                <Plus className="h-3 w-3" /> Add Step
              </button>
            </div>

            {steps.map((step, idx) => (
              <div
                key={idx}
                className="grid grid-cols-1 gap-2 rounded border border-slate-800 bg-slate-900/70 p-2.5 sm:grid-cols-12 sm:items-center"
              >
                <div className="font-mono text-[11px] font-semibold text-cyan-300 sm:col-span-2">
                  Step {idx + 1}
                </div>
                <div className="flex items-center gap-1 sm:col-span-3">
                  <input
                    type="number"
                    min={0}
                    max={10080}
                    aria-label={`Step ${idx + 1} delay minutes`}
                    value={step.delay_minutes}
                    onChange={(e) => {
                      const val = Number(e.target.value);
                      setSteps((prev) =>
                        prev.map((item, i) => (i === idx ? { ...item, delay_minutes: val } : item)),
                      );
                    }}
                    className="w-20 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-white"
                  />
                  <span className="text-[11px] text-slate-400">min</span>
                </div>
                <div className="sm:col-span-3">
                  <select
                    aria-label={`Step ${idx + 1} target type`}
                    value={step.target_type}
                    onChange={(e) => {
                      const nextType = e.target.value as EscalationTargetType;
                      const nextTargetId =
                        nextType === "team"
                          ? (teams[0]?.id ?? "")
                          : nextType === "user"
                            ? (activeMembers[0]?.user_id ?? "")
                            : null;
                      setSteps((prev) =>
                        prev.map((item, i) =>
                          i === idx
                            ? { ...item, target_type: nextType, target_id: nextTargetId }
                            : item,
                        ),
                      );
                    }}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-white"
                  >
                    <option value="team">On-Call Team</option>
                    <option value="user">Specific User</option>
                    <option value="all_responders">All Responders</option>
                  </select>
                </div>
                <div className="flex items-center gap-1.5 sm:col-span-4">
                  {step.target_type === "team" ? (
                    <select
                      aria-label={`Step ${idx + 1} team target`}
                      value={step.target_id ?? ""}
                      onChange={(e) =>
                        setSteps((prev) =>
                          prev.map((item, i) =>
                            i === idx ? { ...item, target_id: e.target.value } : item,
                          ),
                        )
                      }
                      className="flex-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-white"
                    >
                      <option value="">Select team...</option>
                      {teams.map((t) => (
                        <option key={t.id} value={t.id}>
                          {t.name}
                        </option>
                      ))}
                    </select>
                  ) : step.target_type === "user" ? (
                    <select
                      aria-label={`Step ${idx + 1} user target`}
                      value={step.target_id ?? ""}
                      onChange={(e) =>
                        setSteps((prev) =>
                          prev.map((item, i) =>
                            i === idx ? { ...item, target_id: e.target.value } : item,
                          ),
                        )
                      }
                      className="flex-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-white"
                    >
                      <option value="">Select member...</option>
                      {activeMembers.map((m) => (
                        <option key={m.user_id} value={m.user_id}>
                          {m.full_name} ({m.role})
                        </option>
                      ))}
                    </select>
                  ) : (
                    <span className="flex-1 text-[11px] text-slate-400">
                      Broadcast to active engineers &amp; admins
                    </span>
                  )}

                  {steps.length > 1 ? (
                    <button
                      type="button"
                      aria-label={`Remove step ${idx + 1}`}
                      onClick={() => setSteps((prev) => prev.filter((_, i) => i !== idx))}
                      className="rounded p-1 text-slate-400 hover:bg-rose-500/15 hover:text-rose-300"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  ) : null}
                </div>
              </div>
            ))}
          </div>

          {validationError ? <div className="text-rose-300">{validationError}</div> : null}
          {createMut.isError ? <div className="text-rose-300">{createMut.error.message}</div> : null}
          {updateMut.isError ? <div className="text-rose-300">{updateMut.error.message}</div> : null}

          <button
            type="submit"
            disabled={createMut.isPending || updateMut.isPending}
            className="w-full rounded-lg bg-cyan-600 py-2 font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
          >
            {editingPolicyId
              ? updateMut.isPending
                ? "Saving Policy..."
                : "Save Policy Changes"
              : createMut.isPending
                ? "Creating Policy..."
                : "Create Policy"}
          </button>
        </form>
      ) : null}

      {policies.length === 0 ? (
        <div className="text-slate-500">
          No escalation policies configured yet. Bind an escalation policy to a service to automate timed responder notifications.
        </div>
      ) : (
        <div className="space-y-2.5">
          {policies.map((policy) => {
            const boundServices = services.filter((s) => s.escalation_policy_id === policy.id);
            const sortedSteps = policy.steps.slice().sort((a, b) => a.step_order - b.step_order);
            return (
              <div
                key={policy.id}
                className="rounded-lg border border-slate-800 bg-slate-950 p-3 space-y-2"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-white">{policy.name}</span>
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                        {sortedSteps.length} {sortedSteps.length === 1 ? "step" : "steps"}
                      </span>
                      <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                        {boundServices.length} bound{" "}
                        {boundServices.length === 1 ? "service" : "services"}
                      </span>
                    </div>
                    {policy.description ? (
                      <div className="mt-0.5 text-slate-400">{policy.description}</div>
                    ) : null}
                  </div>
                  {isAdmin ? (
                    <div className="flex items-center gap-1">
                      <button
                        type="button"
                        aria-label={`Edit policy ${policy.name}`}
                        onClick={() => openEdit(policy)}
                        className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-cyan-300"
                      >
                        <Pencil className="h-3.5 w-3.5" />
                      </button>
                      {confirmDeleteId === policy.id ? (
                        <button
                          type="button"
                          aria-label={`Confirm delete policy ${policy.name}`}
                          disabled={deleteMut.isPending}
                          onClick={() => deleteMut.mutate(policy.id)}
                          className="rounded bg-rose-600 px-2 py-0.5 text-[10px] font-semibold text-white hover:bg-rose-500"
                        >
                          Confirm
                        </button>
                      ) : (
                        <button
                          type="button"
                          aria-label={`Delete policy ${policy.name}`}
                          onClick={() => setConfirmDeleteId(policy.id)}
                          className="rounded p-1 text-slate-400 hover:bg-rose-500/15 hover:text-rose-300"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                  ) : null}
                </div>

                {deleteMut.isError && confirmDeleteId === policy.id ? (
                  <div className="text-rose-300">{deleteMut.error.message}</div>
                ) : null}

                <div className="space-y-1">
                  {sortedSteps.map((step) => (
                    <div
                      key={step.id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded bg-slate-900/80 px-2.5 py-1.5 text-[11px]"
                    >
                      <span className="font-mono text-cyan-300">
                        Step {step.step_order} •{" "}
                        {step.delay_minutes === 0
                          ? "Immediate (0m)"
                          : `+${step.delay_minutes}m delay`}
                      </span>
                      <span className="text-slate-200">
                        {formatStepTarget(step.target_type, step.target_id, teams, orgMembers)}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
