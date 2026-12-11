import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { IntegrationsPage } from "../features/integrations/IntegrationsPage";
import { AlertSimulatorPage } from "../features/simulator/AlertSimulatorPage";
import { SIMULATOR_SCENARIOS } from "../features/simulator/scenarios";
import { useAuthStore } from "../stores/authStore";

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

describe("Alert Simulator & Monitoring Integrations", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    useAuthStore.getState().setSession("test-jwt-token", {
      id: "user-admin",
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

  it("includes all 12 required Alert Simulator scenario presets", () => {
    const ids = new Set(SIMULATOR_SCENARIOS.map((s) => s.id));
    expect(ids).toContain("single_alert");
    expect(ids).toContain("duplicate_alerts");
    expect(ids).toContain("related_alerts");
    expect(ids).toContain("critical_incident");
    expect(ids).toContain("low_severity");
    expect(ids).toContain("payment_outage");
    expect(ids).toContain("database_failure");
    expect(ids).toContain("cpu_spike");
    expect(ids).toContain("memory_spike");
    expect(ids).toContain("api_latency_spike");
    expect(ids).toContain("scale_100");
    expect(ids).toContain("scale_1000");
  });

  it("executes 100-alert stress run against /api/v1/alerts/webhook and updates live counters", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/alerts/webhook")) {
        const parsed = JSON.parse(String(init?.body)) as { alerts: unknown[] };
        const count = parsed.alerts.length;
        return new Response(
          JSON.stringify({
            received: count,
            source: "prometheus",
            created_incidents: 1,
            attached_alerts: 1,
            deduplicated_alerts: count - 1,
            resolved_alerts: 0,
            suppressed_alerts: 0,
            noop_alerts: 0,
          }),
          { status: 201, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithProviders(<AlertSimulatorPage />);

    // Enter API key
    fireEvent.change(screen.getByLabelText("Webhook Bearer API Key"), {
      target: { value: "itk_live_testkey123" },
    });

    // Select 100 Alerts Stress Test and set rate=0 (max burst) with batch=25 for fast test execution
    fireEvent.click(screen.getByText("100 Alerts Stress Test"));
    fireEvent.change(screen.getByLabelText(/Alerts \/ Webhook Request/i), {
      target: { value: "25" },
    });
    fireEvent.change(screen.getByLabelText(/Alert Generation Rate/i), {
      target: { value: "0" },
    });

    fireEvent.click(screen.getByRole("button", { name: /Run 100 Alerts Stress Test/i }));

    await waitFor(() => {
      expect(screen.getByTestId("stat-alerts-sent")).toHaveTextContent("100");
      expect(screen.getByTestId("stat-successful-requests")).toHaveTextContent("4");
      expect(screen.getByTestId("stat-failed-requests")).toHaveTextContent("0");
      expect(screen.getByTestId("stat-duplicate-alerts")).toHaveTextContent("96");
      expect(screen.getByTestId("stat-incidents-created")).toHaveTextContent("4");
    });

    const webhookCalls = fetchMock.mock.calls.filter(([u]) =>
      String(u).endsWith("/alerts/webhook"),
    );
    expect(webhookCalls).toHaveLength(4);
    expect(webhookCalls[0][1]?.headers).toEqual(
      expect.objectContaining({
        Authorization: "Bearer itk_live_testkey123",
        "X-Alert-Source": "prometheus",
      }),
    );
  });

  it("renders Prometheus status, payload mapping, and Slack missing-credentials guide + simulator", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/integrations/status")) {
        return new Response(
          JSON.stringify({
            prometheus: {
              status: "connected",
              active_api_keys: 1,
              ingested_alerts: 24,
              last_received_at: "2026-12-10T12:00:00Z",
              webhook_endpoint: "/api/v1/alerts/webhook",
              metrics_endpoint: "/metrics",
              payload_mapping: [
                {
                  prometheus_field: "labels.alertname",
                  intellitriage_field: "alert_name",
                  purpose: "Canonical alert identifier",
                },
                {
                  prometheus_field: "labels.severity",
                  intellitriage_field: "severity -> P1..P4",
                  purpose: "Normalized severity & priority",
                },
              ],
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
      if (url.includes("/integrations/slack/simulate")) {
        return new Response(
          JSON.stringify({
            delivered: false,
            mode: "simulated",
            reason: "Simulated via Slack Notification Simulator",
            payload: {
              text: "[P1] Incident #9999: Checkout 5xx Error Spike > 5% (http://localhost:5173/incidents/abc)",
              blocks: [],
              channel: "#incidents",
              metadata: {
                incident_id: "abc-12345678",
                incident_number: 9999,
                severity: "P1",
                affected_services: ["checkout-api", "postgres-primary"],
                alert_count: 6,
                dashboard_link: "http://localhost:5173/incidents/abc-12345678",
              },
            },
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

    renderWithProviders(<IntegrationsPage />);

    // Prometheus tab loads live status & payload mapping
    await waitFor(() => {
      expect(screen.getByTestId("prometheus-connection-status")).toHaveTextContent(/connected/i);
      expect(screen.getByText("labels.alertname")).toBeInTheDocument();
      expect(screen.getByText("Canonical alert identifier")).toBeInTheDocument();
    });

    // Switch to Slack tab -> missing credentials guide + interactive simulator
    fireEvent.click(screen.getByRole("button", { name: /^Slack$/i }));

    await waitFor(() => {
      expect(screen.getByTestId("slack-config-guide")).toBeInTheDocument();
      expect(screen.getByTestId("slack-status-badge")).toHaveTextContent(/Credentials Missing/i);
    });

    fireEvent.click(screen.getByRole("button", { name: /Simulate Slack Notification/i }));

    await waitFor(() => {
      expect(screen.getByTestId("slack-sim-mode")).toHaveTextContent(/simulated/i);
      expect(screen.getByText(/checkout-api, postgres-primary/)).toBeInTheDocument();
      expect(screen.getByText(/Open Incident in IntelliTriage/i)).toHaveAttribute(
        "href",
        "http://localhost:5173/incidents/abc-12345678",
      );
    });
  });
});
