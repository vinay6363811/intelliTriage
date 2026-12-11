import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { IntegrationsPage } from "../features/integrations/IntegrationsPage";
import { AlertSimulatorPage } from "../features/simulator/AlertSimulatorPage";
import { useAuthStore } from "../stores/authStore";

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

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

describe("Phase 7 Simulator Overrides, Slack Preferences & Delivery Telemetry", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    useAuthStore.getState().setSession("p7-jwt", {
      id: "user-admin-p7",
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

  it("supports custom service/env/severity/resolved overrides and renders incident ID links & demo badge", async () => {
    const capturedPayloads: Array<Record<string, unknown>> = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/alerts/webhook")) {
          capturedPayloads.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
          return jsonRes(
            {
              received: 1,
              source: "prometheus",
              created_incidents: 0,
              attached_alerts: 1,
              deduplicated_alerts: 0,
              resolved_alerts: 1,
              suppressed_alerts: 0,
              noop_alerts: 0,
              outcomes: [
                {
                  alert_id: "al-701",
                  incident_id: "inc-701-abcdef",
                  dedup_key: "dk-701",
                  correlation_key: "ck-701",
                  source: "prometheus",
                  outcome: "resolved",
                },
              ],
            },
            200,
          );
        }
        return jsonRes({});
      }),
    );

    renderWithProviders(<AlertSimulatorPage />);

    expect(screen.getByTestId("simulator-demo-badge")).toHaveTextContent(/Test \/ Demo/i);

    fireEvent.change(screen.getByLabelText("Webhook Bearer API Key"), {
      target: { value: "itk_live_p7" },
    });

    // Enable custom overrides & simulate a resolved staging alert with custom labels
    fireEvent.click(screen.getByRole("button", { name: /Single Alert/i }));
    fireEvent.click(screen.getByRole("checkbox", { name: /Apply Custom Overrides/i }));
    fireEvent.change(screen.getByLabelText("Service"), { target: { value: "payment-gateway" } });
    fireEvent.change(screen.getByLabelText("Environment"), { target: { value: "staging" } });
    fireEvent.change(screen.getByLabelText("Alert Severity"), { target: { value: "critical" } });
    fireEvent.change(screen.getByLabelText("Alert Status"), { target: { value: "resolved" } });
    fireEvent.change(screen.getByLabelText(/Alert Name Override/i), {
      target: { value: "CustomPaymentResolved" },
    });
    fireEvent.change(screen.getByLabelText(/Custom Labels/i), {
      target: { value: "team=payments, region=eu-west-1" },
    });

    fireEvent.click(screen.getByRole("button", { name: /Run Single Alert/i }));

    await waitFor(() => {
      expect(screen.getByTestId("stat-correlated-alerts")).toHaveTextContent("1");
      expect(screen.getByTestId("stat-resolved-alerts")).toHaveTextContent("1");
      expect(screen.getByTestId("simulator-incident-links")).toBeInTheDocument();
    });

    const link = screen.getByRole("link", { name: /inc-701-/i });
    expect(link).toHaveAttribute("href", "/incidents/inc-701-abcdef");

    expect(capturedPayloads).toHaveLength(1);
    const body = capturedPayloads[0] as {
      status: string;
      alerts: Array<{ status: string; endsAt?: string; labels: Record<string, string> }>;
    };
    expect(body.status).toBe("resolved");
    expect(body.alerts[0].status).toBe("resolved");
    expect(body.alerts[0].endsAt).toBeTruthy();
    expect(body.alerts[0].labels).toEqual(
      expect.objectContaining({
        alertname: "CustomPaymentResolved",
        service: "payment-gateway",
        env: "staging",
        severity: "critical",
        team: "payments",
        region: "eu-west-1",
        simulator: "true",
      }),
    );
  });

  it("displays simulator error details cleanly on HTTP 401 Unauthorized", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonRes({ message: "Missing webhook Authorization Bearer key" }, 401),
      ),
    );

    renderWithProviders(<AlertSimulatorPage />);
    fireEvent.click(screen.getByRole("button", { name: /Single Alert/i }));
    fireEvent.click(screen.getByRole("button", { name: /Run Single Alert/i }));

    await waitFor(() => {
      expect(screen.getByTestId("stat-failed-requests")).toHaveTextContent("1");
      expect(screen.getByText(/HTTP 401 Unauthorized/i)).toBeInTheDocument();
    });
  });

  it("renders Slack event preferences, masked URL, delivery logs, and Prometheus resolved probe", async () => {
    let savedSlackBody: Record<string, unknown> | null = null;
    let promProbeBody: Record<string, unknown> | null = null;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.includes("/integrations/status")) {
          return jsonRes({
            prometheus: {
              status: "connected",
              active_api_keys: 1,
              ingested_alerts: 10,
              last_received_at: "2026-12-11T09:00:00Z",
              webhook_endpoint: "/api/v1/alerts/webhook",
              metrics_endpoint: "/metrics",
              payload_mapping: [],
            },
            slack: {
              configured: true,
              source: "database",
              is_enabled: true,
              masked_webhook_url: "https://hooks.slack.com/****",
              channel_name: "#ops-critical",
              min_severity: "P2",
              event_preferences: {
                created: true,
                escalated: true,
                acknowledged: true,
                resolved: true,
              },
              total_sent: 4,
              last_sent_at: "2026-12-11T09:30:00Z",
            },
          });
        }
        if (url.includes("/integrations/slack/deliveries")) {
          return jsonRes({
            total_failed: 1,
            items: [
              {
                id: "log-1",
                incident_id: "inc-55",
                status: "sent",
                dedup_tag: "slack:inc-55:created:P1",
                attempt_count: 1,
                error_message: null,
                sent_at: "2026-12-11T09:30:00Z",
              },
              {
                id: "log-2",
                incident_id: "inc-56",
                status: "failed",
                dedup_tag: "slack:inc-56:resolved:P2",
                attempt_count: 3,
                error_message: "Slack HTTP 503: Service Unavailable",
                sent_at: "2026-12-11T09:20:00Z",
              },
            ],
          });
        }
        if (url.includes("/integrations/slack") && init?.method === "PUT") {
          savedSlackBody = JSON.parse(String(init.body)) as Record<string, unknown>;
          return jsonRes({
            configured: true,
            source: "database",
            is_enabled: true,
            masked_webhook_url: "https://hooks.slack.com/****",
            channel_name: "#ops-critical",
            min_severity: "P2",
            event_preferences: savedSlackBody.event_preferences,
          });
        }
        if (url.endsWith("/alerts/webhook")) {
          promProbeBody = JSON.parse(String(init?.body)) as Record<string, unknown>;
          return jsonRes({ received: 1, resolved_alerts: 1 }, 200);
        }
        return jsonRes([]);
      }),
    );

    renderWithProviders(<IntegrationsPage />);

    // Prometheus tab supports testing 'resolved' Alertmanager probes
    await waitFor(() => expect(screen.getByLabelText("Prometheus probe status")).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText("Prometheus probe status"), {
      target: { value: "resolved" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Test Prometheus Webhook/i }));
    await waitFor(() => expect(promProbeBody?.status).toBe("resolved"));

    // Switch to Slack tab -> masked URL, event toggles, delivery table
    fireEvent.click(screen.getByRole("button", { name: /^Slack$/i }));

    await waitFor(() => {
      expect(screen.getByText(/https:\/\/hooks\.slack\.com\/\*\*\*\*/)).toBeInTheDocument();
      expect(screen.getByText("slack:inc-55:created:P1")).toBeInTheDocument();
      expect(screen.getByText("Slack HTTP 503: Service Unavailable")).toBeInTheDocument();
    });

    const resolvedBox = screen.getByRole("checkbox", { name: /Incident Resolved/i });
    fireEvent.click(resolvedBox);
    fireEvent.click(screen.getByRole("button", { name: /Save Slack Config/i }));

    await waitFor(() => expect(savedSlackBody).not.toBeNull());
    expect(
      (savedSlackBody as unknown as { event_preferences: { resolved: boolean } }).event_preferences
        .resolved,
    ).toBe(false);
  });

  it("enforces admin RBAC on Slack webhook configuration while keeping telemetry visible to viewers", async () => {
    useAuthStore.getState().setSession("viewer-jwt", {
      id: "user-viewer",
      email: "viewer@intellitriage.local",
      full_name: "Read Only Viewer",
      role: "viewer",
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/integrations/status")) {
          return jsonRes({
            prometheus: {
              status: "ready",
              active_api_keys: 1,
              ingested_alerts: 0,
              last_received_at: null,
              webhook_endpoint: "/api/v1/alerts/webhook",
              metrics_endpoint: "/metrics",
              payload_mapping: [],
            },
            slack: {
              configured: true,
              source: "database",
              is_enabled: true,
              masked_webhook_url: "https://hooks.slack.com/****",
              channel_name: "#incidents",
              min_severity: "P2",
              total_sent: 1,
              last_sent_at: null,
            },
          });
        }
        if (url.includes("/integrations/slack/deliveries")) {
          return jsonRes({ total_failed: 0, items: [] });
        }
        return jsonRes([]);
      }),
    );

    renderWithProviders(<IntegrationsPage />);
    fireEvent.click(screen.getByRole("button", { name: /^Slack$/i }));

    await waitFor(() => {
      expect(
        screen.getByText(/Slack webhook credentials are managed by users with the/i),
      ).toBeInTheDocument();
    });
    expect(screen.queryByRole("button", { name: /Save Slack Config/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Send Test Delivery/i })).not.toBeInTheDocument();
  });
});
