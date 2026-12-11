import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  Building2,
  CheckCircle2,
  Copy,
  Key,
  Layers,
  ShieldCheck,
  SkipForward,
} from "lucide-react";

import {
  completeCompanyOnboarding,
  fetchCurrentOrganization,
  skipCompanyOnboarding,
} from "../../api/organizations";
import { ApiError } from "../../api/client";
import { useAuthStore } from "../../stores/authStore";
import type { IncidentSeverity, OnboardingCompleteResponse } from "../../types/api";

export function CompanyOnboardingPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const setOrganization = useAuthStore((s) => s.setOrganization);

  const { data: org, isLoading, error } = useQuery({
    queryKey: ["current-organization"],
    queryFn: fetchCurrentOrganization,
  });

  const [industry, setIndustry] = useState("");
  const [companySize, setCompanySize] = useState("11-50");
  const [primaryRegion, setPrimaryRegion] = useState("us-east-1");
  const [timezone, setTimezone] = useState("UTC");
  const [initialTeamName, setInitialTeamName] = useState("Platform On-Call");
  const [initialServiceName, setInitialServiceName] = useState("API Gateway");
  const [initialServiceSeverity, setInitialServiceSeverity] = useState<IncidentSeverity>("P1");
  const [correlationWindow, setCorrelationWindow] = useState(1800);
  const [graceSeconds, setGraceSeconds] = useState(60);
  const [generateApiKey, setGenerateApiKey] = useState(true);
  const [formError, setFormError] = useState<string | null>(null);
  const [completed, setCompleted] = useState<OnboardingCompleteResponse | null>(null);
  const [copiedKey, setCopiedKey] = useState(false);

  useEffect(() => {
    if (org) {
      setIndustry(String(org.profile?.industry || ""));
      setCompanySize(String(org.profile?.company_size || "11-50"));
      setPrimaryRegion(String(org.profile?.primary_region || "us-east-1"));
      setTimezone(String(org.profile?.timezone || "UTC"));
      if (typeof org.settings?.correlation_window_seconds === "number") {
        setCorrelationWindow(org.settings.correlation_window_seconds);
      }
      if (typeof org.settings?.auto_resolve_grace_seconds === "number") {
        setGraceSeconds(org.settings.auto_resolve_grace_seconds);
      }
    }
  }, [org]);

  const completeMut = useMutation({
    mutationFn: completeCompanyOnboarding,
    onSuccess: (res) => {
      setOrganization(res.organization);
      void queryClient.invalidateQueries({ queryKey: ["current-organization"] });
      if (res.initial_api_key_plaintext) {
        setCompleted(res);
      } else {
        navigate("/dashboard", { replace: true });
      }
    },
    onError: (err) => {
      setFormError(err instanceof ApiError ? err.message : "Failed to complete onboarding");
    },
  });

  const skipMut = useMutation({
    mutationFn: skipCompanyOnboarding,
    onSuccess: (updatedOrg) => {
      setOrganization(updatedOrg);
      void queryClient.invalidateQueries({ queryKey: ["current-organization"] });
      navigate("/dashboard", { replace: true });
    },
    onError: (err) => {
      setFormError(err instanceof ApiError ? err.message : "Failed to skip onboarding");
    },
  });

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setFormError(null);
    completeMut.mutate({
      industry: industry.trim() || undefined,
      company_size: companySize || undefined,
      primary_region: primaryRegion.trim() || undefined,
      timezone: timezone.trim() || "UTC",
      initial_team_name: initialTeamName.trim() || undefined,
      initial_service_name: initialServiceName.trim() || undefined,
      initial_service_severity: initialServiceSeverity,
      correlation_window_seconds: correlationWindow,
      auto_resolve_grace_seconds: graceSeconds,
      generate_initial_api_key: generateApiKey,
    });
  };

  if (isLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 text-sm text-slate-400">
        Loading workspace configuration...
      </div>
    );
  }

  if (error || !org) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 px-4">
        <div className="max-w-md rounded-2xl border border-rose-500/40 bg-rose-500/10 p-6 text-xs text-rose-200">
          Unable to load your organization workspace.{" "}
          <button
            type="button"
            onClick={() => navigate("/dashboard")}
            className="ml-2 underline hover:text-white"
          >
            Go to Dashboard
          </button>
        </div>
      </div>
    );
  }

  const isOrgAdmin = org.my_role === "org_admin";

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-950 px-4 py-10">
      <div className="w-full max-w-2xl rounded-2xl border border-slate-800 bg-slate-900/80 p-8 shadow-2xl">
        <div className="mb-6 flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-4">
          <div className="flex items-center gap-3">
            <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-cyan-500/15 ring-1 ring-cyan-500/30">
              <Activity className="h-6 w-6 text-cyan-400" />
            </div>
            <div>
              <h1 className="text-xl font-bold text-white">Welcome to {org.name}</h1>
              <p className="text-xs text-slate-400">
                Workspace slug: <code className="text-cyan-300">{org.slug}</code> • Configure
                incident defaults before entering the console
              </p>
            </div>
          </div>
          {isOrgAdmin && !completed ? (
            <button
              type="button"
              disabled={skipMut.isPending}
              onClick={() => skipMut.mutate()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
            >
              <SkipForward className="h-3.5 w-3.5" />
              Skip Setup
            </button>
          ) : null}
        </div>

        {!isOrgAdmin ? (
          <div className="space-y-4 text-xs">
            <div className="rounded-xl border border-slate-700 bg-slate-950 p-4 text-slate-300">
              Your organization admin handles initial workspace setup. You can proceed directly to
              the operational dashboard.
            </div>
            <button
              type="button"
              onClick={() => navigate("/dashboard", { replace: true })}
              className="rounded-lg bg-cyan-600 px-4 py-2 font-semibold text-white hover:bg-cyan-500"
            >
              Continue to Dashboard
            </button>
          </div>
        ) : completed ? (
          <div className="space-y-5" data-testid="onboarding-completed-panel">
            <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 text-xs text-emerald-100">
              <div className="mb-1.5 flex items-center gap-2 font-semibold">
                <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                <span>Company Onboarding Completed</span>
              </div>
              <p>
                Initialized workspace <strong>{completed.organization.name}</strong>
                {completed.created_team_slug ? ` • Team: ${completed.created_team_slug}` : ""}
                {completed.created_service_slug
                  ? ` • Service: ${completed.created_service_slug}`
                  : ""}
              </p>
            </div>

            {completed.initial_api_key_plaintext ? (
              <div className="space-y-2.5 rounded-xl border border-amber-500/40 bg-slate-950 p-4 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="flex items-center gap-1.5 font-semibold text-amber-200">
                    <Key className="h-4 w-4" />
                    Primary Alertmanager Webhook API Key (Shown Once)
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      if (navigator.clipboard && completed.initial_api_key_plaintext) {
                        void navigator.clipboard.writeText(completed.initial_api_key_plaintext);
                        setCopiedKey(true);
                      }
                    }}
                    className="inline-flex items-center gap-1 rounded border border-slate-700 px-2.5 py-1 text-[11px] text-slate-200 hover:bg-slate-800"
                  >
                    <Copy className="h-3 w-3" />
                    {copiedKey ? "Copied" : "Copy Key"}
                  </button>
                </div>
                <p className="text-[11px] text-slate-400">
                  Save this credential securely in your Alertmanager configuration. It cannot be
                  displayed again after you leave this screen.
                </p>
                <code
                  data-testid="onboarding-api-key-secret"
                  className="block break-all rounded-lg border border-slate-800 bg-slate-900 p-2.5 font-mono text-[11px] text-cyan-300"
                >
                  {completed.initial_api_key_plaintext}
                </code>
              </div>
            ) : null}

            <button
              type="button"
              onClick={() => navigate("/dashboard", { replace: true })}
              className="min-h-[44px] w-full rounded-lg bg-cyan-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-cyan-500"
            >
              Enter Company Incident Console
            </button>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-5 text-xs">
            <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-950/60 p-4">
              <div className="flex items-center gap-2 text-sm font-semibold text-white">
                <Building2 className="h-4 w-4 text-cyan-400" />
                Company Profile
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor="onb-industry" className="mb-1 block text-slate-400">
                    Industry
                  </label>
                  <input
                    id="onb-industry"
                    type="text"
                    value={industry}
                    onChange={(e) => setIndustry(e.target.value)}
                    placeholder="Cloud SaaS / E-Commerce"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                  />
                </div>
                <div>
                  <label htmlFor="onb-size" className="mb-1 block text-slate-400">
                    Organization Size
                  </label>
                  <select
                    id="onb-size"
                    value={companySize}
                    onChange={(e) => setCompanySize(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                  >
                    <option value="1-10">1-10</option>
                    <option value="11-50">11-50</option>
                    <option value="51-200">51-200</option>
                    <option value="201-1000">201-1000</option>
                    <option value="1000+">1000+</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="onb-region" className="mb-1 block text-slate-400">
                    Primary Cloud Region
                  </label>
                  <input
                    id="onb-region"
                    type="text"
                    value={primaryRegion}
                    onChange={(e) => setPrimaryRegion(e.target.value)}
                    placeholder="us-east-1"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                  />
                </div>
                <div>
                  <label htmlFor="onb-timezone" className="mb-1 block text-slate-400">
                    Default Timezone
                  </label>
                  <input
                    id="onb-timezone"
                    type="text"
                    value={timezone}
                    onChange={(e) => setTimezone(e.target.value)}
                    placeholder="UTC"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                  />
                </div>
              </div>
            </div>

            <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-950/60 p-4">
              <div className="flex items-center gap-2 text-sm font-semibold text-white">
                <Layers className="h-4 w-4 text-cyan-400" />
                Starter Team, Monitored Service &amp; Correlation Window
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor="onb-team" className="mb-1 block text-slate-400">
                    First On-Call Team Name
                  </label>
                  <input
                    id="onb-team"
                    type="text"
                    value={initialTeamName}
                    onChange={(e) => setInitialTeamName(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                  />
                </div>
                <div>
                  <label htmlFor="onb-service" className="mb-1 block text-slate-400">
                    Primary Production Service
                  </label>
                  <input
                    id="onb-service"
                    type="text"
                    value={initialServiceName}
                    onChange={(e) => setInitialServiceName(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                  />
                </div>
                <div>
                  <label htmlFor="onb-severity" className="mb-1 block text-slate-400">
                    Default Service Severity
                  </label>
                  <select
                    id="onb-severity"
                    value={initialServiceSeverity}
                    onChange={(e) =>
                      setInitialServiceSeverity(e.target.value as IncidentSeverity)
                    }
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                  >
                    <option value="P1">P1 — Critical</option>
                    <option value="P2">P2 — High</option>
                    <option value="P3">P3 — Warning</option>
                    <option value="P4">P4 — Info</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="onb-corr" className="mb-1 block text-slate-400">
                    Incident Correlation Window (seconds)
                  </label>
                  <input
                    id="onb-corr"
                    type="number"
                    min={30}
                    max={86400}
                    value={correlationWindow}
                    onChange={(e) => setCorrelationWindow(Number(e.target.value) || 1800)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                  />
                </div>
              </div>
              <label className="flex items-center gap-2 pt-1 text-slate-300">
                <input
                  type="checkbox"
                  checked={generateApiKey}
                  onChange={(e) => setGenerateApiKey(e.target.checked)}
                />
                <ShieldCheck className="h-4 w-4 text-cyan-400" />
                Generate organization-scoped Alertmanager Webhook API Key now
              </label>
            </div>

            {formError ? (
              <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-rose-200">
                {formError}
              </div>
            ) : null}

            <button
              type="submit"
              disabled={completeMut.isPending}
              className="min-h-[44px] w-full rounded-lg bg-cyan-600 px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-cyan-500 disabled:opacity-50"
            >
              {completeMut.isPending ? "Configuring Workspace..." : "Complete Company Setup"}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
