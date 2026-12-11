import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  BellRing,
  Building2,
  CheckCircle2,
  Database,
  Download,
  Laptop,
  RefreshCw,
  Save,
  Send,
  ShieldAlert,
  SlidersHorizontal,
  Smartphone,
  Trash2,
  Volume2,
} from "lucide-react";

import {
  fetchPushDeliveries,
  fetchPushSubscriptions,
  sendTestPush,
  updatePushSubscriptionPreferences,
} from "../../api/operations";
import {
  fetchCurrentOrganization,
  updateOrganizationProfile,
  updateOrganizationSettings,
} from "../../api/organizations";
import { ApiError } from "../../api/client";
import { useOfflineAndPwaHooks } from "../../hooks/useOfflineAndPwa";
import { usePushNotifications } from "../../hooks/usePushNotifications";
import { isOrgAdminUser, useAuthStore } from "../../stores/authStore";
import { useUIStore } from "../../stores/uiStore";
import type { IncidentSeverity } from "../../types/api";

export function SettingsPage() {
  const queryClient = useQueryClient();
  const {
    canInstall,
    isInstalled,
    isOffline,
    pwaUpdateAvailable,
    pwaOfflineReady,
    promptInstall,
    applyPwaUpdate,
  } = useOfflineAndPwaHooks();
  const { soundEnabled, toggleSound } = useUIStore();
  const {
    isSupported,
    permission,
    vapidEnabled,
    isSubscribing,
    error: pushError,
    subscribeDevice,
    unsubscribeDevice,
  } = usePushNotifications();

  const [prefMinSeverity, setPrefMinSeverity] = useState<IncidentSeverity>("P2");
  const [prefNotifyResolved, setPrefNotifyResolved] = useState(false);
  const [healthProbe, setHealthProbe] = useState<string | null>(null);
  const [probing, setProbing] = useState(false);

  const setOrganization = useAuthStore((s) => s.setOrganization);
  const user = useAuthStore((s) => s.user);
  const storeOrg = useAuthStore((s) => s.organization);

  const { data: rawOrg } = useQuery({
    queryKey: ["current-organization"],
    queryFn: fetchCurrentOrganization,
  });
  const currentOrg =
    rawOrg && !Array.isArray(rawOrg) && typeof rawOrg.name === "string" ? rawOrg : null;
  const isOrgAdmin = isOrgAdminUser(user, currentOrg ?? storeOrg);

  const [orgName, setOrgName] = useState("");
  const [orgIndustry, setOrgIndustry] = useState("");
  const [orgSize, setOrgSize] = useState("11-50");
  const [orgRegion, setOrgRegion] = useState("");
  const [orgTimezone, setOrgTimezone] = useState("UTC");
  const [orgSupportEmail, setOrgSupportEmail] = useState("");
  const [orgWebsite, setOrgWebsite] = useState("");
  const [profileNotice, setProfileNotice] = useState<string | null>(null);
  const [profileError, setProfileError] = useState<string | null>(null);

  const [corrWindowSec, setCorrWindowSec] = useState(1800);
  const [graceSec, setGraceSec] = useState(60);
  const [retentionDays, setRetentionDays] = useState(30);
  const [slackEnabled, setSlackEnabled] = useState(true);
  const [webpushEnabled, setWebpushEnabled] = useState(true);
  const [settingsNotice, setSettingsNotice] = useState<string | null>(null);
  const [settingsError, setSettingsError] = useState<string | null>(null);

  useEffect(() => {
    if (!currentOrg) return;
    setOrgName(currentOrg.name);
    setOrgIndustry(String(currentOrg.profile?.industry || ""));
    setOrgSize(String(currentOrg.profile?.company_size || "11-50"));
    setOrgRegion(String(currentOrg.profile?.primary_region || ""));
    setOrgTimezone(String(currentOrg.profile?.timezone || "UTC"));
    setOrgSupportEmail(String(currentOrg.profile?.support_email || ""));
    setOrgWebsite(String(currentOrg.profile?.website || ""));

    if (typeof currentOrg.settings?.correlation_window_seconds === "number") {
      setCorrWindowSec(currentOrg.settings.correlation_window_seconds);
    }
    if (typeof currentOrg.settings?.auto_resolve_grace_seconds === "number") {
      setGraceSec(currentOrg.settings.auto_resolve_grace_seconds);
    }
    if (typeof currentOrg.settings?.alert_retention_days === "number") {
      setRetentionDays(currentOrg.settings.alert_retention_days);
    }
    if (typeof currentOrg.settings?.slack_notifications_enabled === "boolean") {
      setSlackEnabled(currentOrg.settings.slack_notifications_enabled);
    }
    if (typeof currentOrg.settings?.webpush_enabled === "boolean") {
      setWebpushEnabled(currentOrg.settings.webpush_enabled);
    }
  }, [currentOrg]);

  const updateProfileMut = useMutation({
    mutationFn: updateOrganizationProfile,
    onSuccess: (updated) => {
      setOrganization(updated);
      void queryClient.invalidateQueries({ queryKey: ["current-organization"] });
      setProfileError(null);
      setProfileNotice("Company profile saved.");
    },
    onError: (err) => {
      setProfileNotice(null);
      setProfileError(err instanceof ApiError ? err.message : "Failed to update company profile");
    },
  });

  const updateSettingsMut = useMutation({
    mutationFn: updateOrganizationSettings,
    onSuccess: (updated) => {
      setOrganization(updated);
      void queryClient.invalidateQueries({ queryKey: ["current-organization"] });
      setSettingsError(null);
      setSettingsNotice("Organization operational settings saved.");
    },
    onError: (err) => {
      setSettingsNotice(null);
      setSettingsError(err instanceof ApiError ? err.message : "Failed to save settings");
    },
  });

  const { data: subscriptions = [] } = useQuery({
    queryKey: ["push-subscriptions", currentOrg?.id ?? storeOrg?.id ?? "default"],
    queryFn: fetchPushSubscriptions,
  });

  const { data: pushDeliveries = [] } = useQuery({
    queryKey: ["push-deliveries", currentOrg?.id ?? storeOrg?.id ?? "default"],
    queryFn: () => fetchPushDeliveries(10),
  });

  const delSubMut = useMutation({
    mutationFn: ({ id, endpoint }: { id: string; endpoint: string }) =>
      unsubscribeDevice(id, endpoint),
    onSuccess: (ok) => {
      if (ok) {
        void queryClient.invalidateQueries({ queryKey: ["push-subscriptions"] });
      }
    },
  });

  const updatePrefMut = useMutation({
    mutationFn: ({
      id,
      min_severity,
      notify_on_resolved,
    }: {
      id: string;
      min_severity?: IncidentSeverity;
      notify_on_resolved?: boolean;
    }) => updatePushSubscriptionPreferences(id, { min_severity, notify_on_resolved }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["push-subscriptions"] }),
  });

  const testPushMut = useMutation({
    mutationFn: (sev: IncidentSeverity) => sendTestPush(sev),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["push-deliveries"] }),
  });

  const runHealthProbe = async () => {
    setProbing(true);
    try {
      const res = await fetch("/health/ready");
      const json = await res.json();
      setHealthProbe(`HTTP ${res.status}: ${JSON.stringify(json)}`);
    } catch {
      setHealthProbe("Unable to reach /health/ready");
    } finally {
      setProbing(false);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold text-white">Settings &amp; Cross-Platform PWA</h1>
        <p className="text-xs text-slate-400">
          Manage company workspace profile, organization correlation settings, PC &amp; Android
          Progressive Web App installation, Web Push preferences, and backend connectivity.
        </p>
      </div>

      {/* Company Profile & Workspace Settings */}
      {currentOrg ? (
        <section
          data-testid="company-settings-section"
          className="grid grid-cols-1 gap-4 lg:grid-cols-12"
        >
          <form
            onSubmit={(e) => {
              e.preventDefault();
              updateProfileMut.mutate({
                name: orgName.trim(),
                industry: orgIndustry.trim() || null,
                company_size: orgSize || null,
                primary_region: orgRegion.trim() || null,
                timezone: orgTimezone.trim() || "UTC",
                support_email: orgSupportEmail.trim() || null,
                website: orgWebsite.trim() || null,
              });
            }}
            className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs lg:col-span-7"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-sm font-semibold text-white">
                <Building2 className="h-4 w-4 text-cyan-400" />
                Company Profile
              </div>
              <div className="flex items-center gap-2 text-[11px]">
                <code className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-cyan-300">
                  {currentOrg.slug}
                </code>
                <span className="rounded border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 uppercase text-emerald-300">
                  {currentOrg.status}
                </span>
              </div>
            </div>

            {!isOrgAdmin ? (
              <div className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-[11px] text-slate-300">
                Read-only view: Only <strong>org_admin</strong> users can update organization
                profile or settings.
              </div>
            ) : null}

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div>
                <label htmlFor="org-name" className="mb-1 block text-slate-400">
                  Company Name
                </label>
                <input
                  id="org-name"
                  type="text"
                  required
                  disabled={!isOrgAdmin}
                  value={orgName}
                  onChange={(e) => setOrgName(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white disabled:opacity-60"
                />
              </div>
              <div>
                <label htmlFor="org-industry" className="mb-1 block text-slate-400">
                  Industry
                </label>
                <input
                  id="org-industry"
                  type="text"
                  disabled={!isOrgAdmin}
                  value={orgIndustry}
                  onChange={(e) => setOrgIndustry(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white disabled:opacity-60"
                />
              </div>
              <div>
                <label htmlFor="org-size" className="mb-1 block text-slate-400">
                  Company Size
                </label>
                <select
                  id="org-size"
                  disabled={!isOrgAdmin}
                  value={orgSize}
                  onChange={(e) => setOrgSize(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white disabled:opacity-60"
                >
                  <option value="1-10">1-10 employees</option>
                  <option value="11-50">11-50 employees</option>
                  <option value="51-200">51-200 employees</option>
                  <option value="201-1000">201-1000 employees</option>
                  <option value="1000+">1000+ employees</option>
                </select>
              </div>
              <div>
                <label htmlFor="org-region" className="mb-1 block text-slate-400">
                  Primary Region
                </label>
                <input
                  id="org-region"
                  type="text"
                  disabled={!isOrgAdmin}
                  value={orgRegion}
                  onChange={(e) => setOrgRegion(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white disabled:opacity-60"
                />
              </div>
              <div>
                <label htmlFor="org-support-email" className="mb-1 block text-slate-400">
                  Incident Support Email
                </label>
                <input
                  id="org-support-email"
                  type="email"
                  disabled={!isOrgAdmin}
                  value={orgSupportEmail}
                  onChange={(e) => setOrgSupportEmail(e.target.value)}
                  placeholder="noc@company.com"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white disabled:opacity-60"
                />
              </div>
              <div>
                <label htmlFor="org-website" className="mb-1 block text-slate-400">
                  Company Website
                </label>
                <input
                  id="org-website"
                  type="url"
                  disabled={!isOrgAdmin}
                  value={orgWebsite}
                  onChange={(e) => setOrgWebsite(e.target.value)}
                  placeholder="https://company.com"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white disabled:opacity-60"
                />
              </div>
              <div>
                <label htmlFor="org-timezone" className="mb-1 block text-slate-400">
                  Default Timezone
                </label>
                <input
                  id="org-timezone"
                  type="text"
                  disabled={!isOrgAdmin}
                  value={orgTimezone}
                  onChange={(e) => setOrgTimezone(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white disabled:opacity-60"
                />
              </div>
            </div>

            {profileError ? (
              <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-2.5 text-rose-200">
                {profileError}
              </div>
            ) : null}
            {profileNotice ? (
              <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-2.5 text-emerald-200">
                {profileNotice}
              </div>
            ) : null}

            {isOrgAdmin ? (
              <button
                type="submit"
                disabled={updateProfileMut.isPending}
                className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-600 px-3.5 py-2 font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
              >
                <Save className="h-3.5 w-3.5" />
                {updateProfileMut.isPending ? "Saving..." : "Save Company Profile"}
              </button>
            ) : null}
          </form>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              updateSettingsMut.mutate({
                correlation_window_seconds: corrWindowSec,
                auto_resolve_grace_seconds: graceSec,
                alert_retention_days: retentionDays,
                slack_notifications_enabled: slackEnabled,
                webpush_enabled: webpushEnabled,
              });
            }}
            className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs lg:col-span-5"
          >
            <div className="flex items-center gap-2 text-sm font-semibold text-white">
              <SlidersHorizontal className="h-4 w-4 text-cyan-400" />
              Organization Settings
            </div>

            <div className="space-y-2.5">
              <div>
                <label htmlFor="org-corr-window" className="mb-1 block text-slate-400">
                  Correlation Window (seconds)
                </label>
                <input
                  id="org-corr-window"
                  type="number"
                  min={30}
                  max={86400}
                  disabled={!isOrgAdmin}
                  value={corrWindowSec}
                  onChange={(e) => setCorrWindowSec(Number(e.target.value) || 1800)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white disabled:opacity-60"
                />
              </div>
              <div>
                <label htmlFor="org-grace-seconds" className="mb-1 block text-slate-400">
                  Auto-Resolve Grace (seconds)
                </label>
                <input
                  id="org-grace-seconds"
                  type="number"
                  min={0}
                  max={3600}
                  disabled={!isOrgAdmin}
                  value={graceSec}
                  onChange={(e) => setGraceSec(Number(e.target.value) || 0)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white disabled:opacity-60"
                />
              </div>
              <div>
                <label htmlFor="org-retention-days" className="mb-1 block text-slate-400">
                  Alert History Retention (days)
                </label>
                <input
                  id="org-retention-days"
                  type="number"
                  min={1}
                  max={365}
                  disabled={!isOrgAdmin}
                  value={retentionDays}
                  onChange={(e) => setRetentionDays(Number(e.target.value) || 30)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white disabled:opacity-60"
                />
              </div>
              <label className="flex items-center gap-2 pt-1 text-slate-300">
                <input
                  type="checkbox"
                  disabled={!isOrgAdmin}
                  checked={slackEnabled}
                  onChange={(e) => setSlackEnabled(e.target.checked)}
                />
                Allow organization Slack notifications
              </label>
              <label className="flex items-center gap-2 text-slate-300">
                <input
                  type="checkbox"
                  disabled={!isOrgAdmin}
                  checked={webpushEnabled}
                  onChange={(e) => setWebpushEnabled(e.target.checked)}
                />
                Allow Web Push notifications
              </label>
            </div>

            {settingsError ? (
              <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-2.5 text-rose-200">
                {settingsError}
              </div>
            ) : null}
            {settingsNotice ? (
              <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-2.5 text-emerald-200">
                {settingsNotice}
              </div>
            ) : null}

            {isOrgAdmin ? (
              <button
                type="submit"
                disabled={updateSettingsMut.isPending}
                className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3.5 py-2 font-semibold text-cyan-200 hover:bg-cyan-500/25 disabled:opacity-50"
              >
                <Save className="h-3.5 w-3.5" />
                {updateSettingsMut.isPending ? "Saving..." : "Save Workspace Settings"}
              </button>
            ) : null}
          </form>
        </section>
      ) : null}

      {/* PWA Installation & Update Status */}
      <section className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs lg:col-span-7">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm font-semibold text-white">
              <Smartphone className="h-4 w-4 text-cyan-400" />
              Progressive Web App Status &amp; Updates
            </div>
            <span
              className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${
                isInstalled
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  : "border-slate-700 bg-slate-950 text-slate-300"
              }`}
            >
              {isInstalled ? "Installed (Standalone Display)" : "Browser Tab Mode"}
            </span>
          </div>

          <div className="grid grid-cols-2 gap-3 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
            <div>
              <div className="text-[11px] text-slate-400">Connectivity</div>
              <div className="mt-0.5 font-semibold text-white">
                {isOffline
                  ? "Offline (Static Shell Only — API Data Not Cached)"
                  : "Online (Connected to FastAPI)"}
              </div>
            </div>
            <div>
              <div className="text-[11px] text-slate-400">Offline Shell Precache</div>
              <div className="mt-0.5 font-semibold text-white">
                {pwaOfflineReady ? "Cached & Ready (/offline.html)" : "Active via Service Worker"}
              </div>
            </div>
          </div>

          <div className="flex flex-wrap gap-2">
            {canInstall ? (
              <button
                type="button"
                onClick={() => void promptInstall()}
                className="inline-flex items-center gap-2 rounded-lg bg-cyan-600 px-3.5 py-2 font-semibold text-white hover:bg-cyan-500"
              >
                <Download className="h-4 w-4" />
                Install IntelliTriage PWA
              </button>
            ) : null}

            {pwaUpdateAvailable ? (
              <button
                type="button"
                onClick={() => void applyPwaUpdate()}
                className="inline-flex items-center gap-2 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3.5 py-2 font-semibold text-cyan-200 hover:bg-cyan-500/25"
              >
                <RefreshCw className="h-4 w-4" />
                Update to Latest Version
              </button>
            ) : (
              <span className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-950 px-3 py-2 text-slate-400">
                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                Application is up to date
              </span>
            )}
          </div>

          {!canInstall && !isInstalled ? (
            <div
              data-testid="pwa-manual-install-callout"
              className="rounded-lg border border-slate-800 bg-slate-950/70 p-2.5 text-[11px] text-slate-300"
            >
              Automatic browser install prompt is currently unavailable. Use your browser&apos;s
              manual install menu described below over HTTPS or <code>localhost</code>.
            </div>
          ) : null}

          {/* Built-in Cross-Platform Installation Instructions */}
          <div
            data-testid="pwa-install-instructions"
            className="grid grid-cols-1 gap-3 border-t border-slate-800 pt-3 sm:grid-cols-2"
          >
            <div className="rounded-lg border border-slate-800 bg-slate-950 p-3">
              <div className="mb-1 flex items-center gap-1.5 font-semibold text-white">
                <Laptop className="h-3.5 w-3.5 text-cyan-400" />
                Desktop Chrome / Edge
              </div>
              <p className="text-[11px] leading-relaxed text-slate-400">
                Open IntelliTriage over HTTPS (or <code>localhost</code>), then click the install
                icon in the address bar or use{" "}
                <strong>Menu -&gt; Apps -&gt; Install IntelliTriage</strong> to launch in
                standalone window mode.
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950 p-3">
              <div className="mb-1 flex items-center gap-1.5 font-semibold text-white">
                <Smartphone className="h-3.5 w-3.5 text-cyan-400" />
                Android Chrome
              </div>
              <p className="text-[11px] leading-relaxed text-slate-400">
                Visit your HTTPS IntelliTriage URL (or USB <code>adb reverse tcp:5173</code>{" "}
                <code>localhost:5173</code>), tap <strong>⋮ -&gt; Install app</strong> /{" "}
                <strong>Add to Home screen</strong>, and accept notifications for P1 incident alerts.
              </p>
            </div>
          </div>
        </div>

        <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs lg:col-span-5">
          <div className="flex items-center gap-2 text-sm font-semibold text-white">
            <Volume2 className="h-4 w-4 text-cyan-400" />
            Audio &amp; Triage Preferences
          </div>
          <p className="text-slate-400">
            Play an audible Web Audio chime when live P1/P2 WebSocket incidents arrive on connected
            sessions.
          </p>
          <button
            type="button"
            onClick={toggleSound}
            className={`rounded-lg border px-3.5 py-2 font-semibold ${
              soundEnabled
                ? "border-cyan-500/40 bg-cyan-500/15 text-cyan-200"
                : "border-slate-700 bg-slate-950 text-slate-300"
            }`}
          >
            Alert Chime: {soundEnabled ? "Enabled" : "Muted"}
          </button>

          <div className="border-t border-slate-800 pt-3">
            <div className="mb-1.5 flex items-center gap-1.5 font-semibold text-slate-200">
              <ShieldAlert className="h-3.5 w-3.5 text-amber-400" />
              VAPID Private Key Security
            </div>
            <p className="text-[11px] text-slate-400">
              VAPID private signing keys remain strictly on the FastAPI backend. Browsers only fetch
              the public ECDSA key via <code>GET /api/v1/push/vapid-public-key</code>.
            </p>
          </div>
        </div>
      </section>

      {/* Web Push Notifications & Per-Device Preferences */}
      <section className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <BellRing className="h-5 w-5 text-cyan-400" />
            <div>
              <h2 className="text-sm font-semibold text-white">
                PC &amp; Android Web Push Notifications
              </h2>
              <p className="text-slate-400">
                Permission: <span className="font-mono text-slate-200">{permission}</span> • VAPID{" "}
                {vapidEnabled ? "configured on backend" : "not configured on backend"} •{" "}
                <span data-testid="push-subscription-status" className="text-slate-200">
                  {subscriptions.length > 0
                    ? `${subscriptions.length} active subscription(s)`
                    : "Not subscribed"}
                </span>
              </p>
            </div>
          </div>

          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={!isSupported || isSubscribing || isOffline}
              onClick={async () => {
                const ok = await subscribeDevice({
                  min_severity: prefMinSeverity,
                  notify_on_resolved: prefNotifyResolved,
                });
                if (ok) {
                  void queryClient.invalidateQueries({ queryKey: ["push-subscriptions"] });
                }
              }}
              className="inline-flex min-h-[40px] items-center gap-1.5 rounded-lg bg-cyan-600 px-3.5 py-2 font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
            >
              <BellRing className="h-4 w-4" />
              {isSubscribing ? "Registering..." : "Enable Push on This Device"}
            </button>

            <button
              type="button"
              onClick={() => testPushMut.mutate(prefMinSeverity)}
              disabled={testPushMut.isPending || subscriptions.length === 0 || isOffline}
              className="inline-flex min-h-[40px] items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
            >
              <Send className="h-3.5 w-3.5" />
              Test Critical Push
            </button>
          </div>
        </div>

        {/* Subscription Preferences */}
        <div className="grid grid-cols-1 gap-3 rounded-lg border border-slate-800 bg-slate-950/60 p-3 sm:grid-cols-2">
          <div>
            <label htmlFor="push-default-severity" className="mb-1 block text-slate-400">
              Minimum Incident Severity
            </label>
            <select
              id="push-default-severity"
              value={prefMinSeverity}
              onChange={(e) => setPrefMinSeverity(e.target.value as IncidentSeverity)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
            >
              <option value="P1">P1 — Critical incidents only</option>
              <option value="P2">P2 — Critical &amp; High incidents</option>
              <option value="P3">P3 — Warning, High &amp; Critical</option>
              <option value="P4">P4 — All incident severities</option>
            </select>
          </div>
          <label className="flex items-center gap-2 self-end rounded-lg border border-slate-800 bg-slate-950 px-3 py-2 text-slate-300">
            <input
              type="checkbox"
              checked={prefNotifyResolved}
              onChange={(e) => setPrefNotifyResolved(e.target.checked)}
            />
            Notify when incidents resolve (auto/manual recovery)
          </label>
        </div>

        {isSupported && permission === "denied" ? (
          <div
            data-testid="push-permission-denied-guide"
            className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-[11px] text-amber-200"
          >
            Notification permission is currently blocked in your browser. Open your site settings
            from the address bar lock or site-controls menu, switch{" "}
            <strong>Notifications</strong> to <strong>Allow</strong>, and click{" "}
            <strong>Enable Push on This Device</strong> again.
          </div>
        ) : null}

        {pushError ? (
          <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-2.5 text-amber-200">
            {pushError}
          </div>
        ) : null}

        {testPushMut.isSuccess ? (
          <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-2.5 text-emerald-200">
            Dispatched diagnostic push to {testPushMut.data.sent} active subscription(s). Click the
            notification to open its incident.
          </div>
        ) : null}

        <div className="space-y-2">
          {subscriptions.length === 0 ? (
            <div className="rounded-lg border border-dashed border-slate-800 bg-slate-950/50 p-4 text-center text-slate-500">
              No active device push subscriptions registered for your user yet.
            </div>
          ) : (
            subscriptions.map((sub) => (
              <div
                key={sub.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-950 p-3"
              >
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-cyan-300">
                      {sub.platform}
                    </span>
                    <span className="rounded bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                      {sub.min_severity}+
                    </span>
                    {sub.notify_on_resolved ? (
                      <span className="rounded bg-emerald-500/15 px-2 py-0.5 text-[10px] text-emerald-300">
                        resolved alerts on
                      </span>
                    ) : null}
                  </div>
                  <div className="mt-1 truncate font-mono text-[11px] text-slate-400">
                    {sub.endpoint}
                  </div>
                </div>

                <div className="flex items-center gap-2">
                  <select
                    aria-label={`Severity preference for ${sub.platform}`}
                    value={sub.min_severity}
                    onChange={(e) =>
                      updatePrefMut.mutate({
                        id: sub.id,
                        min_severity: e.target.value as IncidentSeverity,
                      })
                    }
                    className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-200"
                  >
                    <option value="P1">P1 Only</option>
                    <option value="P2">P2+</option>
                    <option value="P3">P3+</option>
                    <option value="P4">P4 All</option>
                  </select>
                  <label className="flex items-center gap-1.5 text-[11px] text-slate-300">
                    <input
                      type="checkbox"
                      aria-label={`Resolved alerts for ${sub.platform}`}
                      checked={sub.notify_on_resolved}
                      onChange={(e) =>
                        updatePrefMut.mutate({
                          id: sub.id,
                          notify_on_resolved: e.target.checked,
                        })
                      }
                    />
                    Resolved
                  </label>
                  <button
                    type="button"
                    aria-label={`Remove push subscription ${sub.id}`}
                    onClick={() => delSubMut.mutate({ id: sub.id, endpoint: sub.endpoint })}
                    className="rounded p-1.5 text-slate-400 hover:text-rose-400"
                  >
                    <Trash2 className="h-4 w-4" />
                  </button>
                </div>
              </div>
            ))
          )}
        </div>

        {pushDeliveries.length > 0 ? (
          <div
            data-testid="push-delivery-history"
            className="space-y-2 border-t border-slate-800 pt-3"
          >
            <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">
              Recent Organization Push Deliveries
            </div>
            <div className="overflow-x-auto rounded-lg border border-slate-800">
              <table className="w-full text-left text-[11px]">
                <thead className="bg-slate-950 text-slate-400">
                  <tr>
                    <th className="px-3 py-1.5">Status</th>
                    <th className="px-3 py-1.5">Tag</th>
                    <th className="px-3 py-1.5">Detail</th>
                    <th className="px-3 py-1.5">Timestamp</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800 bg-slate-950/60 text-slate-300">
                  {pushDeliveries.map((d) => (
                    <tr key={d.id}>
                      <td className="px-3 py-1.5 font-mono uppercase text-cyan-300">{d.status}</td>
                      <td className="px-3 py-1.5 font-mono text-slate-400">{d.dedup_tag ?? "-"}</td>
                      <td className="px-3 py-1.5 text-slate-400">
                        {d.error_message ?? "Delivered"}
                      </td>
                      <td className="px-3 py-1.5 font-mono text-slate-400">
                        {new Date(d.sent_at).toLocaleString()}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ) : null}
      </section>

      {/* Platform Health Diagnostic */}
      <section className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-sm font-semibold text-white">
            <Activity className="h-4 w-4 text-cyan-400" />
            Platform Readiness Diagnostic
          </div>
          <button
            type="button"
            onClick={() => void runHealthProbe()}
            disabled={probing}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-200 hover:bg-slate-800"
          >
            <Database className="h-3.5 w-3.5" />
            {probing ? "Checking..." : "Check Backend & PostgreSQL"}
          </button>
        </div>
        {healthProbe ? (
          <div className="rounded-lg bg-slate-950 p-3 font-mono text-[11px] text-slate-300">
            {healthProbe}
          </div>
        ) : null}
      </section>
    </div>
  );
}
