import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AnalyticsDashboardPage } from "../features/analytics/AnalyticsDashboardPage";
import { LoginPage } from "../features/auth/LoginPage";
import { IncidentQueuePage } from "../features/incidents/IncidentQueuePage";
import { CorrelationRulesPage } from "../features/rules/CorrelationRulesPage";
import { ServicesPage } from "../features/services/ServicesPage";
import { SilencesPage } from "../features/silences/SilencesPage";
import { useAuthStore } from "../stores/authStore";

function renderWithProviders(ui: React.ReactElement, route = "/") {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, networkMode: "offlineFirst" } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[route]}>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Complete System UI Audit: All Pages, Forms, Filters & Error States", () => {
  beforeEach(() => {
    useAuthStore.getState().setSession("audit-jwt", {
      id: "admin-1",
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
    vi.restoreAllMocks();
  });

  it("tests LoginPage error feedback and valid login redirect", async () => {
    useAuthStore.getState().clearSession();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ message: "Invalid email or password" }), {
          status: 401,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "fresh-jwt",
            user: {
              id: "u1",
              email: "admin@intellitriage.local",
              full_name: "Admin",
              role: "admin",
              is_active: true,
              timezone: "UTC",
              created_at: new Date().toISOString(),
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    renderWithProviders(
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/dashboard" element={<div>Signed In Dashboard</div>} />
      </Routes>,
      "/login",
    );

    fireEvent.change(screen.getByPlaceholderText("Enter password"), {
      target: { value: "wrongpass" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Sign In/i }));

    await waitFor(() => expect(screen.getByText("Invalid email or password")).toBeInTheDocument());

    fireEvent.change(screen.getByPlaceholderText("Enter password"), {
      target: { value: "ValidPassword1!" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Sign In/i }));

    await waitFor(() => expect(screen.getByText("Signed In Dashboard")).toBeInTheDocument());
  });

  it("tests AnalyticsDashboardPage loading, error retry, and window switching", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ message: "Analytics unavailable" }), {
          status: 503,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValue(
        new Response(
          JSON.stringify({
            window_hours: 168,
            total_incidents: 12,
            open_incidents: 3,
            critical_incidents: 1,
            high_incidents: 2,
            resolved_incidents: 9,
            mtta_seconds: 95,
            mttr_seconds: 640,
            total_alerts: 100,
            unique_alerts: 15,
            duplicate_alerts: 85,
            total_alert_events: 100,
            deduplicated_events: 85,
            suppressed_events: 0,
            noise_reduction_ratio: 85,
            incidents_by_severity: [{ key: "P1", count: 1 }],
            top_noisy_alerts: [{ key: "CPUHigh", count: 40 }],
            service_health: [],
            alert_trends: [],
            recent_activity: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    renderWithProviders(<AnalyticsDashboardPage />);

    // Loading then error state
    await waitFor(() => expect(screen.getByText(/Analytics unavailable/i)).toBeInTheDocument());
    fireEvent.click(screen.getByText("Retry"));

    await waitFor(() => expect(screen.getByText("85%")).toBeInTheDocument());

    fireEvent.change(screen.getByDisplayValue("Last 24 Hours"), { target: { value: "168" } });
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("window_hours=168"),
        expect.any(Object),
      );
    });
  });

  it("tests ServicesPage, CorrelationRulesPage, SilencesPage, and IncidentQueuePage search/filter/ack", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/services/dependencies")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/services") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            id: "svc-2",
            slug: "billing-api",
            name: "Billing API",
            default_severity: "P1",
            created_at: new Date().toISOString(),
          }),
          { status: 201, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/services")) {
        return new Response(
          JSON.stringify([
            {
              id: "svc-1",
              slug: "checkout-api",
              name: "Checkout API",
              default_severity: "P1",
              created_at: new Date().toISOString(),
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/correlation-rules/dry-run")) {
        return new Response(
          JSON.stringify({
            dedup_key: "prom:cpu:checkout",
            correlation_key: "svc:checkout-api",
            matched_rule_name: "Prod Rule",
            time_window_seconds: 1800,
            computed_severity: "P2",
            existing_incident_id: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/correlation-rules")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/silences") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            id: "sil-1",
            name: "DB Window",
            matchers: [{ name: "env", value: "staging", is_regex: false }],
            starts_at: new Date().toISOString(),
            ends_at: new Date().toISOString(),
            reason: "Planned maintenance",
            is_active: true,
            created_at: new Date().toISOString(),
          }),
          { status: 201, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/silences")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/incidents/inc-9/acknowledge")) {
        return new Response(JSON.stringify({ id: "inc-9", status: "acknowledged" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/incidents")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: "inc-9",
                incident_number: 9,
                title: "Database Connection Saturation",
                summary: null,
                severity: "P1",
                status: "triggered",
                service_id: null,
                assigned_to: null,
                correlation_key: "svc:postgres",
                priority_score: 100,
                alert_count: 5,
                firing_alert_count: 5,
                first_triggered_at: new Date().toISOString(),
                last_alert_at: new Date().toISOString(),
                acknowledged_at: null,
                resolved_at: null,
                created_at: new Date().toISOString(),
                updated_at: new Date().toISOString(),
              },
            ],
            total: 1,
            limit: 20,
            offset: 0,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    // 1. ServicesPage add service form
    const rSvc = renderWithProviders(<ServicesPage />);
    await waitFor(() => expect(screen.getByText("Checkout API")).toBeInTheDocument());
    fireEvent.change(screen.getByPlaceholderText(/slug/i), { target: { value: "billing-api" } });
    fireEvent.change(screen.getByPlaceholderText("Display Name"), {
      target: { value: "Billing API" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add Service" }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/services",
        expect.objectContaining({ method: "POST" }),
      ),
    );
    rSvc.unmount();

    // 2. CorrelationRulesPage malformed JSON error + valid dry-run
    const rRule = renderWithProviders(<CorrelationRulesPage />);
    const area = screen.getByDisplayValue(/HighCPU/);
    fireEvent.change(area, { target: { value: "{ bad json" } });
    fireEvent.click(screen.getByRole("button", { name: "Evaluate Labels" }));
    expect(screen.getByText(/Invalid JSON payload/i)).toBeInTheDocument();

    fireEvent.change(area, { target: { value: '{"service":"checkout-api"}' } });
    fireEvent.click(screen.getByRole("button", { name: "Evaluate Labels" }));
    await waitFor(() => expect(screen.getByText(/svc:checkout-api/)).toBeInTheDocument());
    rRule.unmount();

    // 3. SilencesPage create silence
    const rSil = renderWithProviders(<SilencesPage />);
    fireEvent.change(screen.getByPlaceholderText(/Silence title/i), {
      target: { value: "DB Window" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Activate Silence" }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/silences",
        expect.objectContaining({ method: "POST" }),
      ),
    );
    rSil.unmount();

    // 4. IncidentQueuePage quick Ack button, search, & severity filter
    const rInc = renderWithProviders(<IncidentQueuePage />);
    await waitFor(() =>
      expect(screen.getByText("Database Connection Saturation")).toBeInTheDocument(),
    );
    fireEvent.click(screen.getByRole("button", { name: "Ack" }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/incidents/inc-9/acknowledge",
        expect.objectContaining({ method: "POST" }),
      ),
    );
    fireEvent.change(screen.getByPlaceholderText(/Search title/i), {
      target: { value: "Database" },
    });
    fireEvent.click(screen.getByRole("button", { name: "P1" }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("severity=P1"),
        expect.any(Object),
      ),
    );
    rInc.unmount();
  });
});
