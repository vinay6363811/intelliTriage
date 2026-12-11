import { ExternalLink } from "lucide-react";

import type { AlertSeverity, AlertStatus, IncidentSeverity, IncidentStatus } from "../../types/api";
import { toSafeHttpUrl } from "../../utils/format";

const SEVERITY_STYLES: Record<IncidentSeverity | AlertSeverity, string> = {
  P1: "bg-rose-500/20 text-rose-300 border-rose-500/40",
  critical: "bg-rose-500/20 text-rose-300 border-rose-500/40",
  P2: "bg-orange-500/20 text-orange-300 border-orange-500/40",
  high: "bg-orange-500/20 text-orange-300 border-orange-500/40",
  P3: "bg-amber-500/15 text-amber-300 border-amber-500/35",
  warning: "bg-amber-500/15 text-amber-300 border-amber-500/35",
  P4: "bg-sky-500/15 text-sky-300 border-sky-500/35",
  info: "bg-sky-500/15 text-sky-300 border-sky-500/35",
};

const STATUS_STYLES: Record<IncidentStatus | AlertStatus, string> = {
  triggered: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  firing: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  acknowledged: "bg-amber-500/15 text-amber-200 border-amber-500/30",
  investigating: "bg-cyan-500/15 text-cyan-200 border-cyan-500/30",
  resolved: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  suppressed: "bg-slate-700/50 text-slate-300 border-slate-600/50",
  expired: "bg-slate-800/80 text-slate-400 border-slate-700",
};

export function SeverityBadge({ severity }: { severity: IncidentSeverity | AlertSeverity }) {
  return (
    <span
      className={`inline-flex items-center rounded border px-2 py-0.5 text-xs font-semibold uppercase tracking-wide ${
        SEVERITY_STYLES[severity] || SEVERITY_STYLES.P3
      }`}
    >
      {severity}
    </span>
  );
}

export function StatusBadge({ status }: { status: IncidentStatus | AlertStatus }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium capitalize ${
        STATUS_STYLES[status] || STATUS_STYLES.triggered
      }`}
    >
      {status === "triggered" || status === "firing" ? (
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-rose-400" />
      ) : null}
      {status}
    </span>
  );
}

export function SafeExternalLink({
  href,
  label,
}: {
  href: string | null | undefined;
  label: string;
}) {
  const safe = toSafeHttpUrl(href);
  if (!safe) return null;
  return (
    <a
      href={safe}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex items-center gap-1 text-xs font-medium text-cyan-400 hover:text-cyan-300"
    >
      {label}
      <ExternalLink className="h-3 w-3" />
    </a>
  );
}
