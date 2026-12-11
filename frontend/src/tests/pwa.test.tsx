import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider, onlineManager } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppShell } from "../components/layout/AppShell";
import { IncidentDetailView } from "../features/incidents/IncidentDetailView";
import { SettingsPage } from "../features/settings/SettingsPage";
import { useAuthStore } from "../stores/authStore";
import { useUIStore } from "../stores/uiStore";

function renderWithProviders(ui: React.ReactElement, initialRoute = "/dashboard") {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, networkMode: "offlineFirst" } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[initialRoute]}>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Cross-Platform PWA, Offline Status, Updates & Push Preferences", () => {
  beforeEach(() => {
    Object.defineProperty(navigator, "onLine", { value: true, configurable: true });
    onlineManager.setOnline(true);
    useUIStore.setState({
      isOffline: false,
      pwaUpdateAvailable: false,
      pwaOfflineReady: false,
      pwaUpdateHandler: null,
      wsStatus: "connected",
    });
    useAuthStore.getState().setSession("test-jwt", {
      id: "user-1",
      email: "responder@intellitriage.local",
      full_name: "On-Call Responder",
      role: "responder",
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
    });
  });

  afterEach(() => {
    useAuthStore.getState().clearSession();
    vi.restoreAllMocks();
  });

  it("displays explicit Online/Offline status, update banner, and install prompt in AppShell", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ ticket: "ws-1" }), { status: 200 })),
    );

    const updateMock = vi.fn(async () => {});
    useUIStore.getState().setPwaUpdateAvailable(true, updateMock);

    renderWithProviders(
      <Routes>
        <Route path="/" element={<AppShell />}>
          <Route path="dashboard" element={<div>Dashboard Body</div>} />
        </Route>
      </Routes>,
      "/dashboard",
    );

    expect(screen.getByTestId("network-status-pill")).toHaveTextContent("Online");
    expect(screen.getByTestId("pwa-update-banner")).toBeInTheDocument();

    // Trigger install prompt via beforeinstallprompt event
    const deferredPrompt = Object.assign(new Event("beforeinstallprompt"), {
      prompt: vi.fn(async () => {}),
      userChoice: Promise.resolve({ outcome: "accepted" as const }),
    });
    fireEvent(window, deferredPrompt);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Install Desktop App/i })).toBeInTheDocument();
    });

    // Click Update App triggers registered service worker update callback
    fireEvent.click(screen.getByRole("button", { name: /Update App/i }));
    await waitFor(() => expect(updateMock).toHaveBeenCalledTimes(1));

    // Switch browser offline -> shows Offline badge + honest offline warning banner
    Object.defineProperty(navigator, "onLine", { value: false, configurable: true });
    fireEvent(window, new Event("offline"));

    await waitFor(() => {
      expect(screen.getByTestId("network-status-pill")).toHaveTextContent("Offline");
      expect(screen.getByTestId("offline-warning-banner")).toBeInTheDocument();
    });

    Object.defineProperty(navigator, "onLine", { value: true, configurable: true });
    fireEvent(window, new Event("online"));
    onlineManager.setOnline(true);
  });

  it("renders PWA install guide, device push preferences, and tests push updates in SettingsPage", async () => {
    const subId = "sub-android-1";
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/push/vapid-public-key")) {
        return new Response(JSON.stringify({ public_key: "pub123", enabled: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes(`/push/subscriptions/${subId}`) && init?.method === "PATCH") {
        return new Response(
          JSON.stringify({
            id: subId,
            platform: "android_pwa",
            endpoint: "https://fcm.googleapis.com/fcm/send/device1",
            min_severity: "P1",
            notify_on_resolved: false,
            is_active: true,
            last_seen_at: new Date().toISOString(),
            created_at: new Date().toISOString(),
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/push/subscriptions")) {
        return new Response(
          JSON.stringify([
            {
              id: subId,
              platform: "android_pwa",
              endpoint: "https://fcm.googleapis.com/fcm/send/device1",
              min_severity: "P2",
              notify_on_resolved: false,
              is_active: true,
              last_seen_at: new Date().toISOString(),
              created_at: new Date().toISOString(),
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/push/test")) {
        return new Response(JSON.stringify({ sent: 1 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithProviders(<SettingsPage />, "/settings");

    await waitFor(() => {
      expect(screen.getByTestId("pwa-install-instructions")).toBeInTheDocument();
      expect(screen.getByText(/Desktop Chrome \/ Edge/i)).toBeInTheDocument();
      expect(screen.getByText(/Android Chrome/i)).toBeInTheDocument();
      expect(screen.getByText("android_pwa")).toBeInTheDocument();
    });

    // Update subscription minimum severity preference from P2 to P1
    fireEvent.change(screen.getByLabelText(/Severity preference for android_pwa/i), {
      target: { value: "P1" },
    });

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        `/api/v1/push/subscriptions/${subId}`,
        expect.objectContaining({ method: "PATCH" }),
      );
    });

    // Dispatch diagnostic test push
    fireEvent.click(screen.getByRole("button", { name: /Test Critical Push/i }));
    await waitFor(() => {
      expect(screen.getByText(/Dispatched diagnostic push to 1 active subscription/i)).toBeInTheDocument();
    });
  });

  it("disables incident triage mutation buttons when offline on IncidentDetailView", async () => {
    useUIStore.setState({ isOffline: true });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/incidents/inc-1")) {
          return new Response(
            JSON.stringify({
              id: "inc-1",
              incident_number: 77,
              title: "Cached P1 Incident",
              summary: "Cached telemetry summary",
              severity: "P1",
              status: "triggered",
              service_id: null,
              assigned_to: null,
              correlation_key: "svc:checkout",
              priority_score: 95,
              alert_count: 3,
              firing_alert_count: 3,
              first_triggered_at: new Date().toISOString(),
              last_alert_at: new Date().toISOString(),
              acknowledged_at: null,
              resolved_at: null,
              created_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
              alerts: [],
              correlation_links: [],
              root_cause_hypotheses: [],
              timeline_entries: [],
              metadata: {},
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );

    renderWithProviders(<IncidentDetailView incidentId="inc-1" />);

    await waitFor(() => {
      expect(screen.getByText("Cached P1 Incident")).toBeInTheDocument();
      expect(screen.getByText(/Offline — actions disabled until reconnected/i)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /Acknowledge/i })).toBeDisabled();
      expect(screen.getByRole("button", { name: /Resolve/i })).toBeDisabled();
    });
  });
});
