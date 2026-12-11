import { useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  BarChart3,
  Bell,
  Building2,
  Download,
  Flame,
  LayoutDashboard,
  Layers,
  LogOut,
  Menu,
  Plug,
  Radio,
  RefreshCw,
  Settings,
  Users,
  Volume2,
  VolumeX,
  Wifi,
  WifiOff,
  X,
  Zap,
} from "lucide-react";

import {
  fetchMyOrganizations,
  logoutRequest,
  switchOrganizationRequest,
} from "../../api/auth";
import { useOfflineAndPwaHooks } from "../../hooks/useOfflineAndPwa";
import { useRealtimeEvents } from "../../hooks/useRealtimeEvents";
import { isOrgAdminUser, useAuthStore } from "../../stores/authStore";
import { useUIStore } from "../../stores/uiStore";
import { SeverityBadge } from "../ui/Badges";

const NAV_ITEMS = [
  { to: "/dashboard", label: "Overview", icon: LayoutDashboard, primaryMobile: true },
  { to: "/alerts", label: "Live Alerts", icon: Radio, primaryMobile: true },
  { to: "/incidents", label: "Incidents", icon: Flame, primaryMobile: true },
  { to: "/analytics", label: "Analytics", icon: BarChart3, primaryMobile: false },
  { to: "/services", label: "Service Health", icon: Layers, primaryMobile: false },
  { to: "/simulator", label: "Alert Simulator", icon: Zap, primaryMobile: false },
  { to: "/integrations", label: "API Integrations", icon: Plug, primaryMobile: false },
  { to: "/users", label: "Users & Access", icon: Users, primaryMobile: false },
  { to: "/settings", label: "Settings", icon: Settings, primaryMobile: true },
];

export function AppShell() {
  useRealtimeEvents();
  const {
    canInstall,
    promptInstall,
    pwaUpdateAvailable,
    applyPwaUpdate,
    dismissPwaUpdate,
  } = useOfflineAndPwaHooks();
  const user = useAuthStore((s) => s.user);
  const accessToken = useAuthStore((s) => s.accessToken);
  const organization = useAuthStore((s) => s.organization) ?? user?.organization ?? null;
  const setSession = useAuthStore((s) => s.setSession);
  const clearSession = useAuthStore((s) => s.clearSession);
  const queryClient = useQueryClient();
  const [switchingOrg, setSwitchingOrg] = useState(false);

  const { data: rawMyOrgs } = useQuery({
    queryKey: ["my-organizations"],
    queryFn: fetchMyOrganizations,
    enabled: Boolean(accessToken),
  });
  const myOrganizations = Array.isArray(rawMyOrgs) ? rawMyOrgs : [];

  const handleSwitchOrganization = async (targetOrgId: string) => {
    if (!targetOrgId || targetOrgId === organization?.id) return;
    setSwitchingOrg(true);
    try {
      const res = await switchOrganizationRequest(targetOrgId);
      const nextOrg = res.organization ?? res.user.organization ?? null;
      await queryClient.cancelQueries();
      useUIStore.getState().resetTenantState();
      useAuthStore.getState().setSimulatorApiKey("");
      setSession(res.access_token, res.user, nextOrg);
      queryClient.clear();
      if (nextOrg && !nextOrg.onboarding_completed && isOrgAdminUser(res.user, nextOrg)) {
        navigate("/onboarding", { replace: true });
      } else if (
        location.pathname.startsWith("/incidents/") ||
        location.pathname === "/onboarding"
      ) {
        navigate(location.pathname === "/onboarding" ? "/dashboard" : "/incidents", {
          replace: true,
        });
      }
    } finally {
      setSwitchingOrg(false);
    }
  };
  const {
    wsStatus,
    wsReconnectAttempt,
    lastWsEventAt,
    triggerWsReconnect,
    isOffline,
    soundEnabled,
    toggleSound,
    toasts,
    dismissToast,
  } = useUIStore();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const navigate = useNavigate();
  const location = useLocation();

  const handleLogout = async () => {
    try {
      await logoutRequest();
    } catch {
      // Clear local session regardless
    }
    await queryClient.cancelQueries();
    useUIStore.getState().resetTenantState();
    queryClient.clear();
    clearSession();
    navigate("/login");
  };

  const wsBadge =
    wsStatus === "connected"
      ? { label: "Live WS", cls: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300" }
      : wsStatus === "reconnecting" || wsStatus === "connecting"
        ? {
            label: wsReconnectAttempt > 0 ? `Reconnecting (#${wsReconnectAttempt})` : "Connecting",
            cls: "border-amber-500/40 bg-amber-500/10 text-amber-300",
          }
        : { label: "Disconnected", cls: "border-slate-700 bg-slate-800 text-slate-400" };

  return (
    <div className="flex min-h-screen flex-col bg-slate-950 text-slate-100 lg:flex-row">
      {/* Desktop Sidebar */}
      <aside className="hidden w-64 shrink-0 flex-col border-r border-slate-800/80 bg-slate-900/70 lg:flex">
        <div className="flex items-center gap-2.5 border-b border-slate-800/80 px-5 py-4">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-cyan-500/15 ring-1 ring-cyan-500/30">
            <Activity className="h-5 w-5 text-cyan-400" />
          </div>
          <div>
            <div className="text-sm font-bold tracking-tight text-white">IntelliTriage</div>
            <div className="text-[11px] text-slate-400">Incident Command</div>
          </div>
        </div>

        <nav className="flex-1 space-y-1 p-3">
          {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              className={({ isActive }) =>
                `flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition ${
                  isActive
                    ? "bg-cyan-500/15 text-cyan-300 ring-1 ring-cyan-500/30"
                    : "text-slate-300 hover:bg-slate-800/70 hover:text-white"
                }`
              }
            >
              <Icon className="h-4 w-4" />
              {label}
            </NavLink>
          ))}
        </nav>

        <div className="border-t border-slate-800/80 p-4 space-y-3">
          {myOrganizations.length > 1 ? (
            <div className="space-y-1">
              <label
                htmlFor="org-workspace-switcher"
                className="block text-[10px] font-semibold uppercase tracking-wider text-slate-400"
              >
                Workspace Switcher
              </label>
              <select
                id="org-workspace-switcher"
                aria-label="Switch organization workspace"
                disabled={switchingOrg}
                value={organization?.id || ""}
                onChange={(e) => void handleSwitchOrganization(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none disabled:opacity-50"
              >
                {myOrganizations.map((orgOpt) => (
                  <option key={orgOpt.id} value={orgOpt.id}>
                    {orgOpt.name} ({orgOpt.my_role || "member"})
                  </option>
                ))}
              </select>
            </div>
          ) : null}

          {canInstall ? (
            <button
              onClick={() => void promptInstall()}
              className="flex w-full items-center justify-center gap-2 rounded-lg bg-cyan-600 px-3 py-2 text-xs font-semibold text-white hover:bg-cyan-500"
            >
              <Download className="h-4 w-4" />
              Install Desktop App
            </button>
          ) : null}
          <div className="flex items-center justify-between text-xs">
            <div className="truncate">
              <div className="truncate font-semibold text-slate-200">{user?.full_name}</div>
              <div className="flex items-center gap-1.5 text-[11px] text-slate-400">
                <span className="uppercase">{organization?.my_role || user?.role}</span>
                {organization ? (
                  <>
                    <span>•</span>
                    <span data-testid="active-org-name" className="truncate text-cyan-300">
                      {organization.name}
                    </span>
                  </>
                ) : null}
              </div>
            </div>
            <button
              onClick={() => void handleLogout()}
              title="Sign out"
              className="rounded-lg p-2 text-slate-400 hover:bg-slate-800 hover:text-rose-300"
            >
              <LogOut className="h-4 w-4" />
            </button>
          </div>
        </div>
      </aside>

      {/* Main Content Area */}
      <div className="flex min-w-0 flex-1 flex-col pb-16 lg:pb-0">
        <header className="sticky top-0 z-20 flex items-center justify-between border-b border-slate-800/80 bg-slate-950/90 px-4 py-2.5 backdrop-blur">
          <div className="flex items-center gap-2.5 lg:hidden">
            <Activity className="h-5 w-5 text-cyan-400" />
            <span className="text-sm font-bold text-white">IntelliTriage</span>
          </div>

          <div className="hidden items-center gap-2 text-xs text-slate-400 lg:flex">
            {organization ? (
              <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-800 bg-slate-900 px-2.5 py-0.5 text-slate-200">
                <Building2 className="h-3.5 w-3.5 text-cyan-400" />
                <span>{organization.name}</span>
                <span className="font-mono text-[10px] text-slate-400">({organization.slug})</span>
              </span>
            ) : null}
            <span>Prometheus Alert Ingestion, Deduplication &amp; Correlation Console</span>
          </div>

          <div className="flex items-center gap-2">
            {canInstall ? (
              <button
                type="button"
                onClick={() => void promptInstall()}
                className="inline-flex items-center gap-1 rounded-full border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-1 text-xs font-medium text-cyan-200 hover:bg-cyan-500/25 lg:hidden"
              >
                <Download className="h-3.5 w-3.5" />
                Install
              </button>
            ) : null}

            <span
              data-testid="network-status-pill"
              className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs font-medium ${
                isOffline
                  ? "border-rose-500/40 bg-rose-500/15 text-rose-200"
                  : "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
              }`}
            >
              {isOffline ? <WifiOff className="h-3.5 w-3.5" /> : <Wifi className="h-3.5 w-3.5" />}
              {isOffline ? "Offline" : "Online"}
            </span>

            <button
              type="button"
              onClick={() => {
                if (wsStatus !== "connected") triggerWsReconnect();
              }}
              title={
                lastWsEventAt
                  ? `Last real-time event: ${new Date(lastWsEventAt).toLocaleTimeString()}`
                  : "WebSocket connection status (click to reconnect when offline)"
              }
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium ${wsBadge.cls}`}
            >
              <span className="h-1.5 w-1.5 rounded-full bg-current" />
              {wsBadge.label}
            </button>

            <button
              onClick={toggleSound}
              title={soundEnabled ? "Mute alert sound" : "Enable alert chime"}
              className="rounded-lg border border-slate-800 bg-slate-900 p-2 text-slate-300 hover:border-slate-700 hover:text-white"
            >
              {soundEnabled ? <Volume2 className="h-4 w-4 text-cyan-400" /> : <VolumeX className="h-4 w-4" />}
            </button>

            <button
              onClick={() => setMobileMenuOpen((v) => !v)}
              className="rounded-lg border border-slate-800 bg-slate-900 p-2 text-slate-300 lg:hidden"
              aria-label="Toggle menu"
            >
              {mobileMenuOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
            </button>
          </div>
        </header>

        {mobileMenuOpen ? (
          <div className="space-y-1 border-b border-slate-800 bg-slate-900 p-3 lg:hidden">
            {NAV_ITEMS.filter((i) => !i.primaryMobile).map(({ to, label, icon: Icon }) => (
              <NavLink
                key={to}
                to={to}
                onClick={() => setMobileMenuOpen(false)}
                className={({ isActive }) =>
                  `flex items-center gap-3 rounded-lg px-3 py-3 text-sm font-medium ${
                    isActive ? "bg-cyan-500/15 text-cyan-300" : "text-slate-300"
                  }`
                }
              >
                <Icon className="h-4 w-4" />
                {label}
              </NavLink>
            ))}
            <button
              onClick={() => void handleLogout()}
              className="flex w-full items-center gap-3 rounded-lg px-3 py-3 text-sm font-medium text-rose-300"
            >
              <LogOut className="h-4 w-4" />
              Sign Out ({user?.email})
            </button>
          </div>
        ) : null}

        {toasts.length > 0 ? (
          <div className="fixed right-4 top-14 z-40 flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-2">
            {toasts.map((toast) => (
              <div
                key={toast.id}
                className="flex items-start justify-between gap-2 rounded-xl border border-slate-700 bg-slate-900/95 p-3 shadow-xl backdrop-blur"
              >
                <div
                  className="min-w-0 flex-1 cursor-pointer"
                  onClick={() => {
                    if (toast.incidentId) {
                      navigate(`/incidents/${toast.incidentId}`);
                    }
                    dismissToast(toast.id);
                  }}
                >
                  <div className="flex items-center gap-2">
                    <Bell className="h-3.5 w-3.5 text-cyan-400" />
                    <span className="text-xs font-semibold text-white">{toast.title}</span>
                    {toast.severity !== "info" ? <SeverityBadge severity={toast.severity} /> : null}
                  </div>
                  <p className="mt-1 truncate text-xs text-slate-300">{toast.message}</p>
                </div>
                <button
                  onClick={() => dismissToast(toast.id)}
                  className="text-slate-400 hover:text-white"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
            ))}
          </div>
        ) : null}

        <main key={organization?.id ?? "default"} className="flex-1 p-4 md:p-6">
          {pwaUpdateAvailable ? (
            <div
              data-testid="pwa-update-banner"
              className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-cyan-500/40 bg-cyan-500/15 px-4 py-3 text-xs text-cyan-100"
            >
              <div className="flex items-center gap-2 font-medium">
                <RefreshCw className="h-4 w-4 text-cyan-300" />
                <span>A newer version of IntelliTriage is available.</span>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => void applyPwaUpdate()}
                  className="rounded-lg bg-cyan-600 px-3 py-1.5 font-semibold text-white hover:bg-cyan-500"
                >
                  Update App
                </button>
                <button
                  type="button"
                  onClick={dismissPwaUpdate}
                  className="rounded-lg border border-cyan-500/30 px-2.5 py-1.5 text-cyan-200 hover:bg-cyan-500/10"
                >
                  Later
                </button>
              </div>
            </div>
          ) : null}

          {isOffline ? (
            <div
              data-testid="offline-warning-banner"
              className="mb-4 flex items-center gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
            >
              <WifiOff className="h-4 w-4 shrink-0" />
              <span>
                Offline mode active — sensitive incident and alert API data is not cached offline.
                Reconnect to reach the FastAPI backend and synchronize live triage updates.
              </span>
            </div>
          ) : null}

          {organization && !organization.onboarding_completed && organization.my_role === "org_admin" ? (
            <div
              data-testid="onboarding-reminder-banner"
              className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-xs text-amber-100"
            >
              <span>
                Finish setting up <strong>{organization.name}</strong> (team, service catalog, and
                initial Alertmanager API key).
              </span>
              <NavLink
                to="/onboarding"
                className="rounded-lg bg-amber-500 px-3 py-1.5 font-semibold text-slate-950 hover:bg-amber-400"
              >
                Resume Onboarding
              </NavLink>
            </div>
          ) : null}

          <Outlet />
        </main>
      </div>

      {/* Android / Mobile Bottom Navigation Bar */}
      <nav className="fixed inset-x-0 bottom-0 z-30 grid grid-cols-4 border-t border-slate-800 bg-slate-950/95 backdrop-blur lg:hidden">
        {NAV_ITEMS.filter((i) => i.primaryMobile).map(({ to, label, icon: Icon }) => (
          <NavLink
            key={to}
            to={to}
            className={({ isActive }) =>
              `flex min-h-[56px] flex-col items-center justify-center gap-1 text-[11px] font-medium ${
                isActive ? "text-cyan-400" : "text-slate-400"
              }`
            }
          >
            <Icon className="h-5 w-5" />
            {label}
          </NavLink>
        ))}
      </nav>
    </div>
  );
}
