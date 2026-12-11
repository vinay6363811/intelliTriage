import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BellRing,
  CheckCircle2,
  Clock,
  Lightbulb,
  MessageSquarePlus,
  RotateCcw,
  SearchCode,
  ShieldCheck,
  Split,
  UserCheck,
} from "lucide-react";

import { fetchUsers } from "../../api/auth";
import { fetchEscalationPolicies, fetchServices } from "../../api/operations";
import {
  acknowledgeIncident,
  addIncidentComment,
  assignIncident,
  fetchIncidentDetail,
  investigateIncident,
  reopenIncident,
  resolveIncident,
  splitIncident,
} from "../../api/incidents";
import { SafeExternalLink, SeverityBadge, StatusBadge } from "../../components/ui/Badges";
import { canOperateIntegrations, useAuthStore } from "../../stores/authStore";
import { useUIStore } from "../../stores/uiStore";
import { formatRelativeTime } from "../../utils/format";

export function IncidentDetailView({ incidentId }: { incidentId: string }) {
  const queryClient = useQueryClient();
  const user = useAuthStore((s) => s.user);
  const organization = useAuthStore((s) => s.organization);
  const isOffline = useUIStore((s) => s.isOffline);
  const canTriage = canOperateIntegrations(user, organization);

  const [comment, setComment] = useState("");
  const [selectedAlerts, setSelectedAlerts] = useState<string[]>([]);
  const [pendingAction, setPendingAction] = useState<"acknowledge" | "resolve" | null>(null);
  const [actionNote, setActionNote] = useState("");

  const { data: incident, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["incident", incidentId],
    queryFn: () => fetchIncidentDetail(incidentId),
  });

  const { data: users = [] } = useQuery({
    queryKey: ["users", organization?.id ?? "default"],
    queryFn: fetchUsers,
    enabled: canTriage,
  });

  const { data: services = [] } = useQuery({
    queryKey: ["services"],
    queryFn: fetchServices,
    enabled: Boolean(incident?.service_id),
  });
  const { data: policies = [] } = useQuery({
    queryKey: ["escalation-policies"],
    queryFn: fetchEscalationPolicies,
    enabled: Boolean(incident?.service_id),
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["incident", incidentId] });
    void queryClient.invalidateQueries({ queryKey: ["incidents"] });
    void queryClient.invalidateQueries({ queryKey: ["analytics"] });
  };

  const ackMut = useMutation({
    mutationFn: (note?: string) => acknowledgeIncident(incidentId, note),
    onSuccess: () => {
      setPendingAction(null);
      setActionNote("");
      invalidate();
    },
  });
  const investigateMut = useMutation({
    mutationFn: () => investigateIncident(incidentId),
    onSuccess: invalidate,
  });
  const resolveMut = useMutation({
    mutationFn: (note?: string) => resolveIncident(incidentId, note),
    onSuccess: () => {
      setPendingAction(null);
      setActionNote("");
      invalidate();
    },
  });
  const reopenMut = useMutation({
    mutationFn: () => reopenIncident(incidentId),
    onSuccess: invalidate,
  });
  const assignMut = useMutation({
    mutationFn: (uid: string | null) => assignIncident(incidentId, uid),
    onSuccess: invalidate,
  });
  const commentMut = useMutation({
    mutationFn: (text: string) => addIncidentComment(incidentId, text),
    onSuccess: () => {
      setComment("");
      invalidate();
    },
  });
  const splitMut = useMutation({
    mutationFn: (alertIds: string[]) => splitIncident(incidentId, alertIds),
    onSuccess: () => {
      setSelectedAlerts([]);
      invalidate();
    },
  });

  if (isLoading) {
    return <div className="p-6 text-sm text-slate-400">Loading incident telemetry...</div>;
  }
  if (isError || !incident) {
    return (
      <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-6 text-sm text-rose-200">
        Unable to load incident details:{" "}
        {error instanceof Error ? error.message : "Unknown error"}
        <button onClick={() => void refetch()} className="ml-3 underline">
          Retry
        </button>
      </div>
    );
  }

  const linkMap = new Map(incident.correlation_links.map((lk) => [lk.alert_id, lk]));
  const derivedServices = Array.from(
    new Set(
      [
        ...(incident.affected_services ?? []),
        incident.service_slug,
        ...incident.alerts.map((a) => a.labels?.service || a.labels?.app),
      ].filter((s): s is string => Boolean(s && s.trim())),
    ),
  );
  const actionError =
    ackMut.error ||
    investigateMut.error ||
    resolveMut.error ||
    reopenMut.error ||
    assignMut.error ||
    commentMut.error ||
    splitMut.error;

  return (
    <div className="space-y-5">
      {actionError ? (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
          Action failed: {actionError instanceof Error ? actionError.message : "Request rejected"}
        </div>
      ) : null}

      {/* Header & Lifecycle Controls */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 md:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="tabular-nums font-mono text-xs text-slate-400">
                #{incident.incident_number}
              </span>
              <SeverityBadge severity={incident.severity} />
              <StatusBadge status={incident.status} />
              {incident.environment ? (
                <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                  env: {incident.environment}
                </span>
              ) : null}
            </div>
            <h2 className="text-lg font-bold text-white">{incident.title}</h2>
            {incident.summary ? <p className="text-sm text-slate-300">{incident.summary}</p> : null}
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="text-slate-400">Affected Services:</span>
              {derivedServices.length > 0 ? (
                derivedServices.map((svc) => (
                  <span
                    key={svc}
                    className="rounded bg-cyan-500/15 px-2 py-0.5 font-mono text-[11px] text-cyan-300"
                  >
                    {svc}
                  </span>
                ))
              ) : (
                <span className="text-slate-500">Unmapped service</span>
              )}
            </div>
            <div className="font-mono text-xs text-slate-500">
              correlation_key: {incident.correlation_key}
            </div>
          </div>

          {canTriage ? (
            <div className="flex flex-wrap items-center gap-2">
              {isOffline ? (
                <span className="rounded border border-rose-500/40 bg-rose-500/10 px-2.5 py-1 text-[11px] text-rose-200">
                  Offline — actions disabled until reconnected
                </span>
              ) : null}
              {incident.status === "triggered" ? (
                <button
                  onClick={() => {
                    setActionNote("");
                    setPendingAction("acknowledge");
                  }}
                  disabled={ackMut.isPending || isOffline}
                  className="inline-flex min-h-[40px] items-center gap-1.5 rounded-lg bg-amber-600 px-3 py-2 text-xs font-semibold text-white hover:bg-amber-500 disabled:opacity-50"
                >
                  <ShieldCheck className="h-4 w-4" />
                  Acknowledge
                </button>
              ) : null}
              {incident.status === "triggered" || incident.status === "acknowledged" ? (
                <button
                  onClick={() => investigateMut.mutate()}
                  disabled={investigateMut.isPending || isOffline}
                  className="inline-flex min-h-[40px] items-center gap-1.5 rounded-lg bg-cyan-600 px-3 py-2 text-xs font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
                >
                  <SearchCode className="h-4 w-4" />
                  Investigate
                </button>
              ) : null}
              {incident.status !== "resolved" ? (
                <button
                  onClick={() => {
                    setActionNote("");
                    setPendingAction("resolve");
                  }}
                  disabled={resolveMut.isPending || isOffline}
                  className="inline-flex min-h-[40px] items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-2 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
                >
                  <CheckCircle2 className="h-4 w-4" />
                  Resolve
                </button>
              ) : (
                <button
                  onClick={() => reopenMut.mutate()}
                  disabled={reopenMut.isPending || isOffline}
                  className="inline-flex min-h-[40px] items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-xs font-semibold text-white hover:bg-slate-700 disabled:opacity-50"
                >
                  <RotateCcw className="h-4 w-4" />
                  Reopen
                </button>
              )}
            </div>
          ) : null}
        </div>

        {pendingAction ? (
          <div className="mt-4 flex flex-wrap items-center gap-2 rounded-lg border border-amber-500/40 bg-slate-950 p-3 text-xs">
            <span className="font-semibold text-amber-200">
              Confirm{" "}
              {pendingAction === "acknowledge" ? "acknowledging" : "resolving"} incident #
              {incident.incident_number}:
            </span>
            <input
              value={actionNote}
              onChange={(e) => setActionNote(e.target.value)}
              placeholder={
                pendingAction === "acknowledge"
                  ? "Optional acknowledgment note..."
                  : "Optional resolution summary..."
              }
              className="min-w-[200px] flex-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
            />
            <button
              type="button"
              onClick={() =>
                pendingAction === "acknowledge"
                  ? ackMut.mutate(actionNote || undefined)
                  : resolveMut.mutate(actionNote || undefined)
              }
              disabled={ackMut.isPending || resolveMut.isPending}
              className="rounded-lg bg-cyan-600 px-3 py-1.5 font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
            >
              {pendingAction === "acknowledge" ? "Confirm Acknowledge" : "Confirm Resolve"}
            </button>
            <button
              type="button"
              onClick={() => {
                setPendingAction(null);
                setActionNote("");
              }}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-slate-300 hover:bg-slate-800"
            >
              Cancel
            </button>
          </div>
        ) : null}

        {/* Metadata & Assignee */}
        <div className="mt-4 grid grid-cols-2 gap-3 border-t border-slate-800 pt-4 text-xs sm:grid-cols-4">
          <div>
            <div className="text-slate-500">Firing / Correlated Alerts</div>
            <div className="tabular-nums font-semibold text-slate-200">
              {incident.firing_alert_count} / {incident.alert_count}
            </div>
          </div>
          <div>
            <div className="text-slate-500">First Triggered</div>
            <div
              className="font-medium text-slate-200"
              title={new Date(incident.first_triggered_at).toLocaleString()}
            >
              {formatRelativeTime(incident.first_triggered_at)}
            </div>
          </div>
          <div>
            <div className="text-slate-500">Last Triggered</div>
            <div
              className="font-medium text-slate-200"
              title={new Date(incident.last_alert_at).toLocaleString()}
            >
              {formatRelativeTime(incident.last_alert_at)}
            </div>
          </div>
          <div>
            <label className="mb-1 flex items-center gap-1 text-slate-500">
              <UserCheck className="h-3 w-3" /> Assignee
            </label>
            <select
              disabled={!canTriage || assignMut.isPending}
              value={incident.assigned_to || ""}
              onChange={(e) => assignMut.mutate(e.target.value || null)}
              className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200"
            >
              <option value="">Unassigned</option>
              {users
                .filter((u) => u.is_active !== false)
                .map((u) => (
                  <option key={u.id} value={u.id}>
                    {u.full_name} ({u.role})
                  </option>
                ))}
            </select>
          </div>
        </div>

        {/* Escalation Policy & Timer Status */}
        {(() => {
          const boundService = services.find((s) => s.id === incident.service_id);
          const boundPolicy = policies.find((p) => p.id === boundService?.escalation_policy_id);
          const totalSteps = boundPolicy?.steps.length ?? 0;
          const currentStep = incident.escalation_step ?? 0;
          const hasNext = Boolean(incident.next_escalation_at);
          const isStopped = incident.status !== "triggered";
          const policyEvents = incident.timeline_entries.filter(
            (e) => e.action === "policy_escalated",
          );

          let statusLabel = "No active escalation";
          let statusTone = "bg-slate-800 text-slate-300";
          if (incident.status === "acknowledged") {
            statusLabel = "Acknowledged (stopped)";
            statusTone = "bg-amber-500/20 text-amber-200";
          } else if (isStopped) {
            statusLabel = `Stopped (${incident.status})`;
            statusTone = "bg-emerald-500/15 text-emerald-300";
          } else if (hasNext) {
            statusLabel = "Pending next step";
            statusTone = "bg-cyan-500/20 text-cyan-200";
          } else if (currentStep > 0) {
            statusLabel = "Final step reached";
            statusTone = "bg-indigo-500/20 text-indigo-200";
          }

          return (
            <div className="mt-4 rounded-lg border border-slate-800 bg-slate-950/80 p-3 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 font-semibold text-white">
                  <BellRing className="h-3.5 w-3.5 text-cyan-400" />
                  <span>Escalation Status</span>
                  {boundPolicy ? (
                    <span className="font-mono text-[11px] font-normal text-cyan-300">
                      ({boundPolicy.name})
                    </span>
                  ) : null}
                </div>
                <span className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${statusTone}`}>
                  {statusLabel}
                </span>
              </div>
              <div className="mt-2 grid grid-cols-1 gap-2 text-[11px] text-slate-400 sm:grid-cols-3">
                <div>
                  Current Step:{" "}
                  <strong className="font-mono text-slate-200">
                    Step {currentStep}
                    {totalSteps > 0 ? ` / ${totalSteps}` : ""}
                  </strong>
                </div>
                <div>
                  Next Escalation:{" "}
                  <strong
                    className="font-mono text-slate-200"
                    title={
                      incident.next_escalation_at
                        ? new Date(incident.next_escalation_at).toLocaleString()
                        : undefined
                    }
                  >
                    {incident.next_escalation_at
                      ? `${formatRelativeTime(incident.next_escalation_at)} (${new Date(
                          incident.next_escalation_at,
                        ).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })})`
                      : isStopped
                        ? "Cleared"
                        : "None scheduled"}
                  </strong>
                </div>
                <div>
                  Policy Notifications:{" "}
                  <strong className="font-mono text-slate-200">
                    {policyEvents.length} dispatched
                  </strong>
                </div>
              </div>
            </div>
          );
        })()}
      </div>

      {/* Root-Cause Hypotheses */}
      {incident.root_cause_hypotheses.length > 0 ? (
        <div className="rounded-xl border border-cyan-500/30 bg-slate-900/70 p-4">
          <h3 className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
            <Lightbulb className="h-4 w-4 text-cyan-400" />
            Root-Cause Hypotheses
          </h3>
          <div className="space-y-3">
            {incident.root_cause_hypotheses.map((hyp, idx) => (
              <div
                key={idx}
                className="rounded-lg border border-slate-800 bg-slate-950/80 p-3 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold text-cyan-200">{hyp.title}</span>
                  <span className="tabular-nums rounded bg-cyan-500/15 px-2 py-0.5 font-mono text-[11px] text-cyan-300">
                    {Math.round(hyp.confidence * 100)}% confidence
                  </span>
                </div>
                <ul className="mt-2 list-disc space-y-1 pl-4 text-slate-300">
                  {hyp.evidence.map((ev, eIdx) => (
                    <li key={eIdx}>{ev}</li>
                  ))}
                </ul>
                <div className="mt-2 rounded bg-slate-900 px-2.5 py-1.5 text-slate-300">
                  <strong className="text-slate-200">Recommended Action:</strong>{" "}
                  {hyp.recommended_action}
                </div>
              </div>
            ))}
          </div>
        </div>
      ) : null}

      {/* Related Alerts */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <div className="mb-3 flex items-center justify-between">
          <h3 className="text-sm font-semibold text-white">
            Related Alerts ({incident.alerts.length})
          </h3>
          {canTriage && selectedAlerts.length > 0 && incident.alerts.length > 1 ? (
            <button
              onClick={() => splitMut.mutate(selectedAlerts)}
              disabled={splitMut.isPending}
              className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs font-medium text-cyan-200 hover:bg-cyan-500/25"
            >
              <Split className="h-3.5 w-3.5" />
              Split {selectedAlerts.length} Alert(s)
            </button>
          ) : null}
        </div>

        <div className="space-y-2.5">
          {incident.alerts.map((alert) => {
            const checked = selectedAlerts.includes(alert.id);
            const corrLink = linkMap.get(alert.id);
            return (
              <div
                key={alert.id}
                className="rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    {canTriage && incident.alerts.length > 1 ? (
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() =>
                          setSelectedAlerts((prev) =>
                            checked ? prev.filter((id) => id !== alert.id) : [...prev, alert.id],
                          )
                        }
                        className="rounded border-slate-700 bg-slate-900"
                      />
                    ) : null}
                    <SeverityBadge severity={alert.severity} />
                    <StatusBadge status={alert.status} />
                    <span className="font-semibold text-white">{alert.alert_name}</span>
                    {corrLink ? (
                      <span className="rounded bg-indigo-500/15 px-2 py-0.5 font-mono text-[11px] text-indigo-300">
                        {corrLink.correlation_reason}
                      </span>
                    ) : null}
                  </div>
                  <div className="flex items-center gap-3">
                    <span className="tabular-nums rounded bg-slate-800 px-2 py-0.5 font-mono text-cyan-300">
                      {alert.occurrence_count}x ({alert.duplicate_count} dup)
                    </span>
                    <SafeExternalLink href={alert.annotations.runbook_url} label="Runbook" />
                  </div>
                </div>

                {alert.annotations.summary ? (
                  <p className="mt-1.5 text-slate-300">{alert.annotations.summary}</p>
                ) : null}

                <div className="mt-2 flex flex-wrap gap-1.5">
                  {Object.entries(alert.labels).map(([k, v]) => (
                    <span
                      key={k}
                      className="rounded bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-slate-300 ring-1 ring-slate-800"
                    >
                      {k}={v}
                    </span>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* Investigation Notes & Timeline */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <h3 className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
          <Clock className="h-4 w-4 text-cyan-400" />
          Investigation Notes &amp; Audit Timeline
        </h3>

        <div className="space-y-3">
          {incident.timeline_entries.map((entry) => (
            <div key={entry.id} className="border-l-2 border-slate-700 pl-3 text-xs">
              <div className="flex items-center gap-2 text-slate-400">
                <span className="font-semibold uppercase text-cyan-300">{entry.action}</span>
                <span>•</span>
                <span>{entry.actor_type}</span>
                <span>•</span>
                <span>{formatRelativeTime(entry.created_at)}</span>
              </div>
              {entry.comment ? (
                <p className="mt-1 rounded bg-slate-950 p-2 text-slate-200">{entry.comment}</p>
              ) : null}
            </div>
          ))}
        </div>

        {canTriage ? (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (!comment.trim()) return;
              commentMut.mutate(comment);
            }}
            className="mt-4 flex gap-2"
          >
            <input
              value={comment}
              onChange={(e) => setComment(e.target.value)}
              placeholder="Add investigation note or mitigation step..."
              className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white focus:border-cyan-500 focus:outline-none"
            />
            <button
              type="submit"
              disabled={commentMut.isPending || !comment.trim()}
              className="inline-flex min-h-[40px] items-center gap-1.5 rounded-lg bg-cyan-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
            >
              <MessageSquarePlus className="h-4 w-4" />
              Add Note
            </button>
          </form>
        ) : null}
      </div>
    </div>
  );
}
