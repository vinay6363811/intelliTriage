import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppShell } from "../components/layout/AppShell";
import { SettingsPage } from "../features/settings/SettingsPage";
import { useAuthStore } from "../stores/authStore";
import { useUIStore } from "../stores/uiStore";
import swSource from "../sw.ts?raw";

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function renderWithProviders(ui: React.ReactElement, queryClient?: QueryClient) {
  const qc =
    queryClient ??
    new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
  return {
    qc,
    ...render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>{ui}</MemoryRouter>
      </QueryClientProvider>,
    ),
  };
}

describe("Phase 8 PWA Manifest, Workbox Cache Security, Install & Push Flows", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    useAuthStore.getState().setSession("p8-jwt", {
      id: "user-admin-p8",
      email: "admin@intellitriage.local",
      full_name: "Platform Admin",
      role: "admin",
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
    });
  });

  afterEach(() => {
    useAuthStore.getState().clearSession();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("enforces strict NetworkOnly policy on /api, /health, /metrics and purges legacy API read cache", () => {
    expect(swSource).toContain('caches.delete("intellitriage-api-reads")');
    expect(swSource).not.toContain('cacheName: "intellitriage-api-reads"');
    expect(swSource).toContain('url.pathname.startsWith("/api/")');
    expect(swSource).toContain('url.pathname.startsWith("/health/")');
    expect(swSource).toContain('url.pathname.startsWith("/metrics")');
    expect(swSource).toContain("new NetworkOnly()");
    expect(swSource).toContain("denylist: [/^\\/api\\//, /^\\/health\\//, /^\\/metrics/]");
    expect(swSource).toContain('matchPrecache("/offline.html")');
    expect(swSource).toContain('addEventListener("notificationclick"');
  });

  it("displays fallback manual install callout when beforeinstallprompt is unavailable and prompts when triggered", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/push/vapid-public-key")) {
          return jsonRes({ public_key: "pub-test", enabled: true });
        }
        return jsonRes([]);
      }),
    );

    renderWithProviders(<SettingsPage />);

    expect(await screen.findByTestId("pwa-manual-install-callout")).toBeInTheDocument();
    expect(screen.getByTestId("pwa-install-instructions")).toBeInTheDocument();

    const promptSpy = vi.fn().mockResolvedValue(undefined);
    const installEvent = new Event("beforeinstallprompt") as Event & {
      prompt: () => Promise<void>;
      userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
    };
    installEvent.preventDefault = vi.fn();
    installEvent.prompt = promptSpy;
    installEvent.userChoice = Promise.resolve({ outcome: "accepted" });

    act(() => {
      window.dispatchEvent(installEvent);
    });

    const installBtn = await screen.findByRole("button", { name: /Install IntelliTriage PWA/i });
    fireEvent.click(installBtn);

    await waitFor(() => {
      expect(promptSpy).toHaveBeenCalledTimes(1);
    });
  });

  it("shows denied permission recovery guidance and cleans up both backend & browser push subscription on remove", async () => {
    const deleteCalls: string[] = [];
    const subEndpoint = "https://fcm.googleapis.com/fcm/send/device-sub-1";

    vi.stubGlobal(
      "Notification",
      Object.assign(vi.fn(), {
        permission: "denied",
        requestPermission: vi.fn().mockResolvedValue("denied"),
      }),
    );

    const browserUnsubscribeSpy = vi.fn().mockResolvedValue(true);
    Object.defineProperty(navigator, "serviceWorker", {
      configurable: true,
      value: {
        ready: Promise.resolve({
          pushManager: {
            getSubscription: vi.fn().mockResolvedValue({
              endpoint: subEndpoint,
              unsubscribe: browserUnsubscribeSpy,
            }),
          },
        }),
      },
    });
    vi.stubGlobal("PushManager", function PushManagerMock() {});

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/push/vapid-public-key")) {
          return jsonRes({ public_key: "pub-test", enabled: true });
        }
        if (url.endsWith("/push/subscriptions") && (!init?.method || init.method === "GET")) {
          return jsonRes([
            {
              id: "sub-p8-1",
              platform: "desktop_pwa",
              endpoint: subEndpoint,
              min_severity: "P2",
              notify_on_resolved: false,
              is_active: true,
              last_seen_at: new Date().toISOString(),
              created_at: new Date().toISOString(),
            },
          ]);
        }
        if (url.endsWith("/push/subscriptions/sub-p8-1") && init?.method === "DELETE") {
          deleteCalls.push(url);
          return new Response(null, { status: 204 });
        }
        return jsonRes({});
      }),
    );

    renderWithProviders(<SettingsPage />);

    expect(await screen.findByTestId("push-permission-denied-guide")).toBeInTheDocument();
    expect(screen.getByTestId("push-subscription-status")).toHaveTextContent("1 active subscription(s)");

    const removeBtn = await screen.findByLabelText("Remove push subscription sub-p8-1");
    fireEvent.click(removeBtn);

    await waitFor(() => {
      expect(deleteCalls).toHaveLength(1);
      expect(browserUnsubscribeSpy).toHaveBeenCalledTimes(1);
    });
  });

  it("triggers WS reconnect and React Query refresh when browser transitions from offline back to online", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, "invalidateQueries");
    const initialNonce = useUIStore.getState().manualReconnectNonce;
    useUIStore.setState({ wsStatus: "disconnected" });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/auth/ws-ticket")) {
          return jsonRes({ ticket: "ws-tkt", expires_in_seconds: 30 });
        }
        return jsonRes({});
      }),
    );

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/incidents"]}>
          <Routes>
            <Route element={<AppShell />}>
              <Route path="/incidents" element={<div>Incidents View</div>} />
            </Route>
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    act(() => {
      window.dispatchEvent(new Event("offline"));
      useUIStore.setState({ wsStatus: "disconnected" });
    });
    expect(screen.getByTestId("offline-warning-banner")).toHaveTextContent(
      /sensitive incident and alert API data is not cached offline/i,
    );

    act(() => {
      window.dispatchEvent(new Event("online"));
    });

    await waitFor(() => {
      expect(screen.getByTestId("network-status-pill")).toHaveTextContent("Online");
      expect(useUIStore.getState().manualReconnectNonce).toBeGreaterThan(initialNonce);
      expect(invalidateSpy).toHaveBeenCalled();
    });
  });
});
