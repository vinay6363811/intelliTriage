import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppShell } from "../components/layout/AppShell";
import { AlertExplorerPage } from "../features/alerts/AlertExplorerPage";
import { LoginPage } from "../features/auth/LoginPage";
import { IncidentQueuePage } from "../features/incidents/IncidentQueuePage";
import { SimulateAlertModal } from "../features/incidents/SimulateAlertModal";
import { useAuthStore } from "../stores/authStore";
import swSource from "../sw.ts?raw";

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("Phase I — Android PWA Service Worker, Offline UX & Mobile Responsive Flows", () => {
  beforeEach(() => {
    Object.defineProperty(navigator, "onLine", { value: true, configurable: true });
    window.sessionStorage.clear();
  });

  afterEach(() => {
    useAuthStore.getState().clearSession();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("hardens Workbox Service Worker against private API caching, cross-origin leakage, and open redirects", () => {
    expect(swSource).toContain('request.headers.has("authorization")');
    expect(swSource).toContain("url.origin !== self.location.origin");
    expect(swSource).toContain('url.pathname.startsWith("/api/")');
    expect(swSource).toContain('url.pathname.startsWith("/health/")');
    expect(swSource).toContain('url.pathname.startsWith("/metrics")');
    expect(swSource).toContain("new NetworkOnly()");
    expect(swSource).toContain("denylist: [/^\\/api\\//, /^\\/health\\//, /^\\/metrics/]");
    expect(swSource).toContain('rawUrl.startsWith("/") && !rawUrl.startsWith("//")');
    expect(swSource).toContain("client.url.startsWith(self.location.origin)");
    expect(swSource).toContain('matchPrecache("/offline.html")');
    expect(swSource).toContain('type === "SKIP_WAITING"');
  });

  it("displays an honest offline warning on LoginPage when Android connectivity drops and clears it when online", () => {
    render(
      <MemoryRouter>
        <LoginPage />
      </MemoryRouter>,
    );

    expect(screen.queryByTestId("login-offline-banner")).not.toBeInTheDocument();

    act(() => {
      Object.defineProperty(navigator, "onLine", { value: false, configurable: true });
      window.dispatchEvent(new Event("offline"));
    });
    expect(screen.getByTestId("login-offline-banner")).toHaveTextContent(/currently offline/i);

    act(() => {
      Object.defineProperty(navigator, "onLine", { value: true, configurable: true });
      window.dispatchEvent(new Event("online"));
    });
    expect(screen.queryByTestId("login-offline-banner")).not.toBeInTheDocument();
  });

  it("renders mobile-scrollable SimulateAlertModal with Android 40px+ close & submit touch targets", () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const onClose = vi.fn();

    render(
      <QueryClientProvider client={qc}>
        <SimulateAlertModal open onClose={onClose} />
      </QueryClientProvider>,
    );

    const closeBtn = screen.getByRole("button", { name: /Close modal/i });
    expect(closeBtn).toHaveClass("min-h-[40px]", "min-w-[40px]");
    expect(screen.getByRole("button", { name: /Send Alert Batch/i })).toHaveClass("min-h-[44px]");

    fireEvent.click(closeBtn);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("renders accessible Android touch controls on AlertExplorerPage history modal and AppShell mobile bar", async () => {
    useAuthStore.getState().setSession("p-i-jwt", {
      id: "user-p-i",
      email: "oncall@intellitriage.local",
      full_name: "Android Responder",
      role: "responder",
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/alerts/alert-1/events")) {
          return jsonRes([
            {
              id: "ev-1",
              event_type: "firing",
              payload: { labels: { service: "checkout-api" } },
              received_at: new Date().toISOString(),
            },
          ]);
        }
        if (url.includes("/alerts")) {
          return jsonRes({
            items: [
              {
                id: "alert-1",
                alert_name: "PodCrashLoop",
                source: "prometheus",
                severity: "critical",
                status: "firing",
                dedup_key: "dedup-1",
                occurrence_count: 4,
                duplicate_count: 3,
                first_seen_at: new Date().toISOString(),
                last_seen_at: new Date().toISOString(),
                incident_id: "inc-mobile-1",
                labels: { service: "checkout-api", env: "prod" },
                annotations: {},
              },
            ],
            total: 1,
          });
        }
        if (url.includes("/auth/ws-ticket")) {
          return jsonRes({ ticket: "tkt", expires_in_seconds: 30 });
        }
        return jsonRes([]);
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/alerts"]}>
          <Routes>
            <Route element={<AppShell />}>
              <Route path="/alerts" element={<AlertExplorerPage />} />
              <Route path="/incidents/:id" element={<IncidentQueuePage />} />
            </Route>
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("PodCrashLoop")).toBeInTheDocument();

    // Mobile fixed bottom navigation renders primary destinations
    const mobileNavLinks = document.querySelectorAll("nav.fixed.bottom-0 a");
    expect(mobileNavLinks.length).toBe(4);

    // Open Alert Event History modal and verify accessible touch close button
    fireEvent.click(screen.getByRole("button", { name: /History/i }));
    const closeHistoryBtn = await screen.findByRole("button", { name: /Close alert history/i });
    expect(closeHistoryBtn).toHaveClass("min-h-[40px]", "min-w-[40px]");
    fireEvent.click(closeHistoryBtn);

    await waitFor(() => {
      expect(screen.queryByRole("button", { name: /Close alert history/i })).not.toBeInTheDocument();
    });
  });
});
