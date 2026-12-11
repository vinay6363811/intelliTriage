import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { OverviewDashboardPage } from "../features/dashboard/OverviewDashboardPage";
import { IntegrationsPage } from "../features/integrations/IntegrationsPage";
import { AlertSimulatorPage } from "../features/simulator/AlertSimulatorPage";
import { useAuthStore } from "../stores/authStore";
import type { OrganizationSummary } from "../types/api";

function renderWithProviders(ui: React.ReactElement) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

function setAlphaSession() {
  const org: OrganizationSummary = {
    id: "org-alpha-f",
    name: "Alpha Payments Inc",
    slug: "alpha-payments",
    status: "active",
    is_default: false,
    onboarding_completed: true,
    my_role: "org_admin",
  };
  useAuthStore.getState().setSession(
    "jwt-phase-f",
    {
      id: "user-alpha-admin",
      email: "alice@alpha-f.io",
      full_name: "Alice Admin",
      role: "admin",
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
      organization: org,
    },
    org,
  );
}

describe("Phase F Organization Ingestion Status, Telemetry & Error Handling UI", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    setAlphaSession();
  });

  afterEach(() => {
    useAuthStore.getState().clearSession();
    vi.unstubAllGlobals();
  });

  it("displays organization workspace ingestion counters, replay badges & 403 probe error banner", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";

        if (url.endsWith("/integrations/status")) {
          return new Response(
            JSON.stringify({
              prometheus: {
                status: "disabled",
                is_enabled: false,
                organization_slug: "alpha-payments",
                active_api_keys: 1,
                ingested_alerts: 4,
                firing_alerts: 2,
                total_alert_occurrences: 14,
                duplicate_alerts_suppressed: 10,
                open_incidents: 2,
                last_received_at: "2026-12-11T09:00:00Z",
                webhook_endpoint: "/api/v1/webhooks/prometheus/alpha-payments",
                metrics_endpoint: "/metrics",
                payload_mapping: [],
              },
              slack: {
                configured: false,
                source: "none",
                is_enabled: false,
                channel_name: "#incidents",
                min_severity: "P2",
                total_sent: 0,
                last_sent_at: null,
              },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }

        if (url.endsWith("/integrations/prometheus") && method === "GET") {
          return new Response(
            JSON.stringify({
              provider: "prometheus",
              organization_id: "org-alpha-f",
              organization_name: "Alpha Payments Inc",
              organization_slug: "alpha-payments",
              is_enabled: false,
              status: "disabled",
              webhook_url: "https://app.intellitriage.io/api/v1/webhooks/prometheus/alpha-payments",
              legacy_webhook_url: "/api/v1/alerts/webhook",
              metrics_endpoint: "/metrics",
              active_credentials_count: 1,
              total_credentials_count: 1,
              ingested_alerts: 4,
              firing_alerts: 2,
              total_alert_occurrences: 14,
              duplicate_alerts_suppressed: 10,
              open_incidents: 2,
              last_delivery_at: "2026-12-11T09:00:00Z",
              last_delivery_status: "rejected",
              last_error_at: "2026-12-11T09:00:00Z",
              last_error_message: "Prometheus integration is disabled for this organization",
              credentials: [],
              payload_mapping: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }

        if (url.includes("/integrations/prometheus/deliveries")) {
          return new Response(
            JSON.stringify({
              total: 1,
              failed_count: 0,
              items: [
                {
                  id: "del-replay-1",
                  provider: "prometheus",
                  api_key_id: "cred-1",
                  key_prefix: "itk_live_f1",
                  endpoint: "/api/v1/webhooks/prometheus/alpha-payments",
                  http_status: 200,
                  status: "succeeded",
                  source: "prometheus",
                  alert_count: 1,
                  created_incidents: 0,
                  deduplicated_alerts: 0,
                  error_code: "idempotent_replay",
                  error_message: null,
                  client_ip: "127.0.0.1",
                  is_test: false,
                  idempotent_replay: true,
                  created_at: "2026-12-11T09:00:00Z",
                },
              ],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }

        if (url.endsWith("/webhooks/prometheus/alpha-payments") && method === "POST") {
          return new Response(
            JSON.stringify({
              code: "forbidden",
              message: "Prometheus integration is disabled for this organization",
            }),
            { status: 403, headers: { "Content-Type": "application/json" } },
          );
        }

        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );

    renderWithProviders(<IntegrationsPage />);

    await waitFor(() => {
      const countsBox = screen.getByTestId("prometheus-workspace-counts");
      expect(countsBox).toHaveTextContent("14");
      expect(countsBox).toHaveTextContent("10");
      expect(countsBox).toHaveTextContent("2");
    });
    expect(await screen.findByText(/succeeded \(replay\)/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Test Prometheus Webhook/i }));
    expect(await screen.findByTestId("prometheus-probe-error")).toHaveTextContent(
      "Prometheus integration is disabled for this organization",
    );
  });

  it("routes AlertSimulatorPage scenario runs to org-specific Prometheus endpoint and shows 403 rejection", async () => {
    const postUrls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        postUrls.push(url);
        if (url.includes("/webhooks/prometheus/")) {
          return new Response(
            JSON.stringify({
              code: "forbidden",
              message: "Webhook credential does not belong to target organization",
            }),
            { status: 403, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(JSON.stringify({}), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );

    renderWithProviders(<AlertSimulatorPage />);

    expect(
      screen.getByText(/\/api\/v1\/webhooks\/prometheus\/alpha-payments/),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByText("Single Alert"));
    fireEvent.click(screen.getByRole("button", { name: /Run Single Alert/i }));

    await waitFor(() => {
      expect(postUrls.some((u) => u.endsWith("/api/v1/webhooks/prometheus/alpha-payments"))).toBe(
        true,
      );
      expect(
        screen.getAllByText(/Webhook credential does not belong to target organization/i).length,
      ).toBeGreaterThanOrEqual(1);
    });
  });

  it("renders organization workspace badge on OverviewDashboardPage", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/analytics/summary")) {
          return new Response(
            JSON.stringify({
              window_hours: 24,
              total_incidents: 3,
              open_incidents: 2,
              critical_incidents: 1,
              high_incidents: 1,
              warning_incidents: 0,
              info_incidents: 0,
              resolved_incidents: 1,
              mtta_seconds: null,
              mttr_seconds: null,
              total_alerts: 12,
              active_alerts: 2,
              unique_alerts: 3,
              duplicate_alerts: 9,
              total_alert_events: 12,
              deduplicated_events: 9,
              suppressed_events: 0,
              noise_reduction_ratio: 75,
              incidents_by_severity: [],
              top_noisy_alerts: [],
              service_health: [],
              alert_trends: [],
              incident_trends: [],
              recent_activity: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(JSON.stringify({ items: [], total: 0, limit: 5, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );

    renderWithProviders(<OverviewDashboardPage />);
    expect(await screen.findByTestId("overview-org-badge")).toHaveTextContent(
      "Alpha Payments Inc (alpha-payments)",
    );
  });
});
