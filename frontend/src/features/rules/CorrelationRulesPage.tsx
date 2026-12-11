import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FlaskConical, Plus, Trash2 } from "lucide-react";

import {
  createCorrelationRule,
  deleteCorrelationRule,
  dryRunCorrelationRule,
  fetchCorrelationRules,
  toggleCorrelationRule,
} from "../../api/operations";
import { canOperateIntegrations, isOrgAdminUser, useAuthStore } from "../../stores/authStore";
import type { CorrelationDryRunResponse, IncidentSeverity } from "../../types/api";

export function CorrelationRulesPage() {
  const queryClient = useQueryClient();
  const user = useAuthStore((s) => s.user);
  const organization = useAuthStore((s) => s.organization);
  const isAdmin = isOrgAdminUser(user, organization);
  const canTest = canOperateIntegrations(user, organization);

  const [name, setName] = useState("");
  const [priority, setPriority] = useState(25);
  const [matchKey, setMatchKey] = useState("env");
  const [matchVal, setMatchVal] = useState("prod");
  const [groupBy, setGroupBy] = useState("env,cluster,service");
  const [windowSec, setWindowSec] = useState(1800);
  const [severityOverride, setSeverityOverride] = useState<string>("");

  const [dryLabelsJson, setDryLabelsJson] = useState(
    '{"alertname":"HighCPU","env":"prod","cluster":"us-east-1","service":"checkout-api","severity":"warning"}',
  );
  const [dryParseError, setDryParseError] = useState<string | null>(null);
  const [dryResult, setDryResult] = useState<CorrelationDryRunResponse | null>(null);

  const { data: rules = [] } = useQuery({
    queryKey: ["correlation-rules"],
    queryFn: fetchCorrelationRules,
  });

  const createMut = useMutation({
    mutationFn: createCorrelationRule,
    onSuccess: () => {
      setName("");
      void queryClient.invalidateQueries({ queryKey: ["correlation-rules"] });
    },
  });

  const toggleMut = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) =>
      toggleCorrelationRule(id, enabled),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["correlation-rules"] }),
  });

  const deleteMut = useMutation({
    mutationFn: deleteCorrelationRule,
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["correlation-rules"] }),
  });

  const dryMut = useMutation({
    mutationFn: dryRunCorrelationRule,
    onSuccess: (res) => setDryResult(res),
  });

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold text-white">Correlation & Grouping Rules</h1>
        <p className="text-xs text-slate-400">
          Priority-ordered rules map Prometheus labels into deterministic incident correlation keys.
        </p>
      </div>

      <div className="grid grid-cols-1 gap-6 xl:grid-cols-12">
        <div className="space-y-3 xl:col-span-7">
          {rules.map((rule) => (
            <div
              key={rule.id}
              className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-cyan-300">
                    Prio {rule.priority}
                  </span>
                  <span className="text-sm font-semibold text-white">{rule.name}</span>
                  {rule.severity_override ? (
                    <span className="rounded bg-rose-500/20 px-2 py-0.5 font-semibold text-rose-300">
                      Force {rule.severity_override}
                    </span>
                  ) : null}
                </div>
                {isAdmin ? (
                  <div className="flex items-center gap-2">
                    <button
                      onClick={() => toggleMut.mutate({ id: rule.id, enabled: !rule.is_enabled })}
                      className={`rounded px-2.5 py-1 font-medium ${
                        rule.is_enabled
                          ? "bg-emerald-500/15 text-emerald-300"
                          : "bg-slate-800 text-slate-400"
                      }`}
                    >
                      {rule.is_enabled ? "Enabled" : "Disabled"}
                    </button>
                    <button
                      onClick={() => deleteMut.mutate(rule.id)}
                      className="rounded p-1 text-slate-400 hover:text-rose-400"
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  </div>
                ) : null}
              </div>

              <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-3 text-slate-300">
                <div>
                  <span className="text-slate-500">Match: </span>
                  <span className="font-mono">{JSON.stringify(rule.match_labels)}</span>
                </div>
                <div>
                  <span className="text-slate-500">Group By: </span>
                  <span className="font-mono">{rule.group_by_keys.join(", ")}</span>
                </div>
                <div>
                  <span className="text-slate-500">Window: </span>
                  <span>{rule.time_window_seconds}s</span>
                </div>
              </div>
            </div>
          ))}
        </div>

        <div className="space-y-4 xl:col-span-5">
          {isAdmin ? (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                createMut.mutate({
                  name,
                  priority,
                  is_enabled: true,
                  match_labels: { [matchKey]: matchVal },
                  group_by_keys: groupBy
                    .split(",")
                    .map((k) => k.trim())
                    .filter(Boolean),
                  time_window_seconds: windowSec,
                  severity_override: (severityOverride as IncidentSeverity) || null,
                });
              }}
              className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/70 p-4 text-xs"
            >
              <div className="flex items-center gap-2 text-sm font-semibold text-white">
                <Plus className="h-4 w-4 text-cyan-400" />
                Add Correlation Rule
              </div>
              <input
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Rule name (e.g. Group DB Cluster Alerts)"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
              <div className="grid grid-cols-2 gap-2">
                <input
                  value={matchKey}
                  onChange={(e) => setMatchKey(e.target.value)}
                  placeholder="Match label key"
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                />
                <input
                  value={matchVal}
                  onChange={(e) => setMatchVal(e.target.value)}
                  placeholder="Value or regex:..."
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                />
              </div>
              <input
                value={groupBy}
                onChange={(e) => setGroupBy(e.target.value)}
                placeholder="group_by_keys (comma separated)"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
              <div className="grid grid-cols-3 gap-2">
                <input
                  type="number"
                  value={priority}
                  onChange={(e) => setPriority(Number(e.target.value))}
                  placeholder="Priority"
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                />
                <input
                  type="number"
                  value={windowSec}
                  onChange={(e) => setWindowSec(Number(e.target.value))}
                  placeholder="Window (s)"
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                />
                <select
                  value={severityOverride}
                  onChange={(e) => setSeverityOverride(e.target.value)}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 text-white"
                >
                  <option value="">Auto Sev</option>
                  <option value="P1">P1</option>
                  <option value="P2">P2</option>
                  <option value="P3">P3</option>
                  <option value="P4">P4</option>
                </select>
              </div>
              <button
                type="submit"
                disabled={createMut.isPending}
                className="w-full rounded-lg bg-cyan-600 py-2 font-semibold text-white hover:bg-cyan-500"
              >
                Save Rule
              </button>
            </form>
          ) : null}

          {canTest ? (
            <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/70 p-4 text-xs">
              <div className="flex items-center gap-2 text-sm font-semibold text-white">
                <FlaskConical className="h-4 w-4 text-cyan-400" />
                Dry-Run Correlation Tester
              </div>
              <textarea
                rows={4}
                value={dryLabelsJson}
                onChange={(e) => setDryLabelsJson(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 p-2.5 font-mono text-[11px] text-slate-200"
              />
              <button
                type="button"
                onClick={() => {
                  try {
                    const parsed = JSON.parse(dryLabelsJson) as Record<string, string>;
                    setDryParseError(null);
                    dryMut.mutate(parsed);
                  } catch {
                    setDryParseError("Invalid JSON payload; expected an object of string labels.");
                  }
                }}
                className="w-full rounded-lg border border-cyan-500/40 bg-cyan-500/15 py-2 font-semibold text-cyan-200 hover:bg-cyan-500/25"
              >
                Evaluate Labels
              </button>

              {dryParseError ? (
                <div className="rounded bg-rose-500/10 p-2 text-rose-300">{dryParseError}</div>
              ) : null}

              {dryResult ? (
                <div className="space-y-1 rounded-lg bg-slate-950 p-3 font-mono text-[11px] text-slate-300">
                  <div>rule: {dryResult.matched_rule_name || "Default Topology Fallback"}</div>
                  <div className="break-all">correlation_key: {dryResult.correlation_key}</div>
                  <div className="break-all">dedup_key: {dryResult.dedup_key}</div>
                  <div>severity: {dryResult.computed_severity}</div>
                  <div>
                    active_incident: {dryResult.existing_incident_id || "Will create new incident"}
                  </div>
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}
