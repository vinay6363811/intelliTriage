import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BellOff, Plus, Trash2 } from "lucide-react";

import { createSilence, expireSilence, fetchSilences } from "../../api/operations";
import { canOperateIntegrations, useAuthStore } from "../../stores/authStore";
import { formatRelativeTime } from "../../utils/format";

export function SilencesPage() {
  const queryClient = useQueryClient();
  const user = useAuthStore((s) => s.user);
  const organization = useAuthStore((s) => s.organization);
  const canEdit = canOperateIntegrations(user, organization);

  const [name, setName] = useState("");
  const [matcherName, setMatcherName] = useState("env");
  const [matcherValue, setMatcherValue] = useState("staging");
  const [durationMinutes, setDurationMinutes] = useState(60);
  const [reason, setReason] = useState("Planned maintenance deployment");

  const { data: silences = [] } = useQuery({
    queryKey: ["silences"],
    queryFn: () => fetchSilences(false),
  });

  const createMut = useMutation({
    mutationFn: createSilence,
    onSuccess: () => {
      setName("");
      void queryClient.invalidateQueries({ queryKey: ["silences"] });
    },
  });

  const expireMut = useMutation({
    mutationFn: expireSilence,
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["silences"] }),
  });

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold text-white">Maintenance Silences</h1>
        <p className="text-xs text-slate-400">
          Matching firing alerts are recorded as suppressed without creating noisy incidents.
        </p>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <div className="space-y-3 lg:col-span-7">
          {silences.length === 0 ? (
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-6 text-xs text-slate-400">
              No active silence windows.
            </div>
          ) : (
            silences.map((s) => (
              <div key={s.id} className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <BellOff className="h-4 w-4 text-amber-400" />
                    <span className="text-sm font-semibold text-white">{s.name}</span>
                  </div>
                  {canEdit ? (
                    <button
                      onClick={() => expireMut.mutate(s.id)}
                      className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-1 text-slate-300 hover:text-rose-300"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                      Expire
                    </button>
                  ) : null}
                </div>
                <p className="mt-1.5 text-slate-300">{s.reason}</p>
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {s.matchers.map((m, idx) => (
                    <span key={idx} className="rounded bg-slate-950 px-2 py-0.5 font-mono text-cyan-300">
                      {m.name}={m.value}
                    </span>
                  ))}
                </div>
                <div className="mt-2 text-slate-500">
                  Ends {new Date(s.ends_at).toLocaleString()} (created {formatRelativeTime(s.created_at)})
                </div>
              </div>
            ))
          )}
        </div>

        {canEdit ? (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const now = new Date();
              const ends = new Date(now.getTime() + durationMinutes * 60000);
              createMut.mutate({
                name,
                matchers: [{ name: matcherName, value: matcherValue, is_regex: false }],
                starts_at: now.toISOString(),
                ends_at: ends.toISOString(),
                reason,
              });
            }}
            className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/70 p-4 text-xs lg:col-span-5"
          >
            <div className="flex items-center gap-2 text-sm font-semibold text-white">
              <Plus className="h-4 w-4 text-cyan-400" />
              Create Silence Window
            </div>
            <input
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Silence title (e.g. Staging DB Upgrade)"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
            />
            <div className="grid grid-cols-2 gap-2">
              <input
                value={matcherName}
                onChange={(e) => setMatcherName(e.target.value)}
                placeholder="Label key"
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
              <input
                value={matcherValue}
                onChange={(e) => setMatcherValue(e.target.value)}
                placeholder="Label value"
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
              />
            </div>
            <input
              type="number"
              min={5}
              max={10080}
              value={durationMinutes}
              onChange={(e) => setDurationMinutes(Number(e.target.value))}
              placeholder="Duration (minutes)"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
            />
            <input
              required
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="Reason"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
            />
            <button
              type="submit"
              disabled={createMut.isPending}
              className="w-full rounded-lg bg-cyan-600 py-2 font-semibold text-white hover:bg-cyan-500"
            >
              Activate Silence
            </button>
          </form>
        ) : null}
      </div>
    </div>
  );
}
