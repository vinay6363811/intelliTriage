import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AlertExplorerPage } from "../features/alerts/AlertExplorerPage";
import { OverviewDashboardPage } from "../features/dashboard/OverviewDashboardPage";
import { IncidentDetailView } from "../features/incidents/IncidentDetailView";
import { IncidentQueuePage } from "../features/incidents/IncidentQueuePage";
import { IntegrationsPage } from "../features/integrations/IntegrationsPage";
import { ServicesPage } from "../features/services/ServicesPage";
import { AlertSimulatorPage } from "../features/simulator/AlertSimulatorPage";
import { UsersAccessPage } from "../features/users/UsersAccessPage";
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

describe("Complete IntelliTriage Dashboard & Actions", () => {
  beforeEach(() => {
    useAuthStore.getState().setSession("test-jwt-token", {
      id: "user-1",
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

  it("renders OverviewDashboardPage with live API KPIs, charts, service health & activity", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        return new Response(
          JSON.stringify({
            window_hours: 24,
            total_incidents: 4,
            open_incidents: 2,
            critical_incidents: 1,
            high_incidents: 1,
            warning_incidents: 3,
            info_incidents: 2,
            resolved_incidents: 2,
            mtta_seconds: 45,
            mttr_seconds: 180,
            total_alerts: 25,
            active_alerts: 6,
            unique_alerts: 5,
            duplicate_alerts: 20,
            total_alert_events: 25,
            deduplicated_events: 20,
            suppressed_events: 0,
            noise_reduction_ratio: 80.0,
            incidents_by_severity: [
              { key: "P1", count: 1 },
              { key: "P2", count: 1 },
            ],
            top_noisy_alerts: [{ key: "Checkout5xxHigh", count: 12 }],
            service_health: [
              {
                service_id: "svc-1",
                slug: "checkout-api",
                name: "Checkout API",
                default_severity: "P1",
                open_incidents: 1,
                critical_incidents: 1,
                high_incidents: 0,
                warning_incidents: 0,
                info_incidents: 0,
                highest_severity: "P1",
                environments: ["prod"],
                firing_alerts: 2,
                health_status: "critical",
              },
            ],
            alert_trends: [
              { bucket: "12-10 14:00", total_events: 25, unique_alerts: 5, duplicate_events: 20 },
            ],
            incident_trends: [
              { bucket: "12-10 14:00", triggered_incidents: 2, resolved_incidents: 1 },
            ],
            recent_activity: [
              {
                id: "act-1",
                incident_id: "inc-1",
                incident_number: 1001,
                incident_title: "Checkout API 5xx Surge",
                severity: "P1",
                action: "created",
                actor_type: "prometheus",
                comment: null,
                created_at: new Date().toISOString(),
              },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    renderWithProviders(<OverviewDashboardPage />);

    await waitFor(() => {
      expect(screen.getByText("Overview Dashboard")).toBeInTheDocument();
      expect(screen.getByText("80%")).toBeInTheDocument();
      expect(screen.getByText("25")).toBeInTheDocument();
      expect(screen.getByText("Warning Incidents (P3)")).toBeInTheDocument();
      expect(screen.getByText("Info Incidents (P4)")).toBeInTheDocument();
      expect(screen.getByText("Active Alerts")).toBeInTheDocument();
      expect(screen.getByText("Incident Trends Over Time")).toBeInTheDocument();
      expect(screen.getByText("Checkout API")).toBeInTheDocument();
      expect(screen.getByText("prod")).toBeInTheDocument();
      expect(screen.getByText("Checkout API 5xx Surge")).toBeInTheDocument();
    });
  });

  it("supports Investigate, Acknowledge, Resolve, Root-Cause Hypotheses & Notes on IncidentDetailView", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/incidents/inc-1")) {
        return new Response(
          JSON.stringify({
            id: "inc-1",
            incident_number: 1001,
            title: "DB Pool Exhaustion",
            summary: "Postgres connections saturated",
            correlation_key: "default:prod:us-east-1:svc=postgres-primary",
            status: "triggered",
            severity: "P1",
            priority_score: 100,
            service_id: "svc-1",
            assigned_to: null,
            acknowledged_by: null,
            resolved_by: null,
            alert_count: 2,
            firing_alert_count: 2,
            first_triggered_at: new Date().toISOString(),
            last_alert_at: new Date().toISOString(),
            acknowledged_at: null,
            resolved_at: null,
            auto_resolve_enabled: true,
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
            alerts: [
              {
                id: "al-1",
                incident_id: "inc-1",
                fingerprint: "fp1",
                dedup_key: "prometheus:fp1",
                alert_name: "PostgresConnectionsHigh",
                status: "firing",
                severity: "critical",
                source: "prometheus",
                labels: { service: "postgres-primary", env: "prod" },
                annotations: { summary: "Connections at 98%" },
                generator_url: null,
                starts_at: new Date().toISOString(),
                ends_at: null,
                occurrence_count: 6,
                duplicate_count: 5,
                is_flapping: false,
                first_seen_at: new Date().toISOString(),
                last_seen_at: new Date().toISOString(),
              },
            ],
            correlation_links: [
              {
                alert_id: "al-1",
                correlation_reason: "service_dependency:checkout-api<->postgres-primary",
                correlation_score: 85,
                linked_at: new Date().toISOString(),
              },
            ],
            root_cause_hypotheses: [
              {
                title: "Cascading Dependency Impact (checkout-api<->postgres-primary)",
                confidence: 0.88,
                category: "service_dependency",
                evidence: ["Initial alert fired on postgres-primary"],
                recommended_action: "Inspect Postgres max_connections",
              },
            ],
            timeline_entries: [],
            metadata: {},
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/users")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ id: "inc-1", status: "investigating" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithProviders(<IncidentDetailView incidentId="inc-1" />);

    await waitFor(() => {
      expect(screen.getByText("DB Pool Exhaustion")).toBeInTheDocument();
      expect(screen.getByText("Affected Services:")).toBeInTheDocument();
      expect(screen.getByText("postgres-primary")).toBeInTheDocument();
      expect(screen.getByText(/Cascading Dependency Impact/)).toBeInTheDocument();
      expect(screen.getByText("88% confidence")).toBeInTheDocument();
      expect(screen.getByText("6x (5 dup)")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByText("Resolve"));
    expect(screen.getByText(/Confirm resolving incident #1001/i)).toBeInTheDocument();
    fireEvent.click(screen.getByText("Confirm Resolve"));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/incidents/inc-1/resolve",
        expect.objectContaining({ method: "POST" }),
      );
    });

    fireEvent.click(screen.getByText("Investigate"));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/incidents/inc-1/investigate",
        expect.objectContaining({ method: "POST" }),
      );
    });

    fireEvent.change(screen.getByPlaceholderText(/Add investigation note/), {
      target: { value: "Increased connection pool limit" },
    });
    fireEvent.click(screen.getByText("Add Note"));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/incidents/inc-1/comments",
        expect.objectContaining({ method: "POST" }),
      );
    });
  });

  it("renders Live Alerts, Simulator, Integrations, and Users & Access pages", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/alerts")) {
          return new Response(
            JSON.stringify({
              items: [
                {
                  id: "al-dedup-1",
                  incident_id: "inc-1",
                  fingerprint: "fp-1",
                  dedup_key: "prometheus:fp-1",
                  alert_name: "Checkout5xxHigh",
                  status: "firing",
                  severity: "critical",
                  source: "prometheus",
                  labels: { service: "checkout-api" },
                  annotations: {},
                  generator_url: null,
                  starts_at: new Date().toISOString(),
                  ends_at: null,
                  occurrence_count: 4,
                  duplicate_count: 3,
                  is_flapping: false,
                  first_seen_at: new Date().toISOString(),
                  last_seen_at: new Date().toISOString(),
                },
              ],
              total: 1,
              limit: 20,
              offset: 0,
            }),
            {
              status: 200,
              headers: { "Content-Type": "application/json" },
            },
          );
        }
        if (url.includes("/audit-logs")) {
          return new Response(JSON.stringify({ items: [], total: 0, limit: 25, offset: 0 }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );

    const r1 = renderWithProviders(<AlertExplorerPage />);
    await waitFor(() => {
      expect(screen.getByText("Live Alerts")).toBeInTheDocument();
      expect(screen.getByText("3 deduplicated")).toBeInTheDocument();
      expect(screen.getByText("4x (3 dup)")).toBeInTheDocument();
      expect(screen.getByText("svc: checkout-api")).toBeInTheDocument();
    });
    r1.unmount();

    const r2 = renderWithProviders(<AlertSimulatorPage />);
    expect(screen.getByText("Alert Simulator")).toBeInTheDocument();
    r2.unmount();

    const r3 = renderWithProviders(<IntegrationsPage />);
    await waitFor(() => expect(screen.getByText("API Integrations & Routing")).toBeInTheDocument());
    r3.unmount();

    const r4 = renderWithProviders(<UsersAccessPage />);
    await waitFor(() => expect(screen.getByText(/User & Access Management/)).toBeInTheDocument());
    r4.unmount();
  });

  it("supports service filtering, incident queue metadata, service health highest severity/env, and action error display", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/analytics/summary")) {
        return new Response(
          JSON.stringify({
            window_hours: 24,
            total_incidents: 1,
            open_incidents: 1,
            critical_incidents: 1,
            high_incidents: 0,
            warning_incidents: 0,
            info_incidents: 0,
            resolved_incidents: 0,
            total_alerts: 2,
            active_alerts: 2,
            unique_alerts: 1,
            duplicate_alerts: 1,
            total_alert_events: 2,
            deduplicated_events: 1,
            suppressed_events: 0,
            noise_reduction_ratio: 50,
            incidents_by_severity: [],
            top_noisy_alerts: [],
            service_health: [
              {
                service_id: "svc-checkout",
                slug: "checkout-api",
                name: "Checkout API",
                default_severity: "P2",
                open_incidents: 1,
                critical_incidents: 1,
                high_incidents: 0,
                highest_severity: "P1",
                environments: ["prod"],
                firing_alerts: 3,
                health_status: "critical",
              },
            ],
            alert_trends: [],
            incident_trends: [],
            recent_activity: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/services/dependencies")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/services")) {
        return new Response(
          JSON.stringify([
            {
              id: "svc-checkout",
              slug: "checkout-api",
              name: "Checkout API",
              default_severity: "P2",
              created_at: new Date().toISOString(),
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/incidents/inc-err/acknowledge") && init?.method === "POST") {
        return new Response(JSON.stringify({ message: "Insufficient permissions for ack" }), {
          status: 403,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/incidents/inc-err")) {
        return new Response(
          JSON.stringify({
            id: "inc-err",
            incident_number: 1055,
            title: "Payment Gateway Failure",
            summary: "502 responses from upstream",
            correlation_key: "default:prod:us-east-1:svc=checkout-api",
            status: "triggered",
            severity: "P1",
            priority_score: 100,
            service_id: "svc-checkout",
            service_name: "Checkout API",
            service_slug: "checkout-api",
            environment: "prod",
            affected_services: ["checkout-api"],
            assigned_to: null,
            acknowledged_by: null,
            resolved_by: null,
            alert_count: 2,
            firing_alert_count: 2,
            first_triggered_at: new Date().toISOString(),
            last_alert_at: new Date().toISOString(),
            acknowledged_at: null,
            resolved_at: null,
            auto_resolve_enabled: true,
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
      if (url.includes("/incidents")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: "inc-err",
                incident_number: 1055,
                title: "Payment Gateway Failure",
                summary: "502 responses from upstream",
                correlation_key: "default:prod:us-east-1:svc=checkout-api",
                status: "triggered",
                severity: "P1",
                priority_score: 100,
                service_id: "svc-checkout",
                service_name: "Checkout API",
                service_slug: "checkout-api",
                environment: "prod",
                affected_services: ["checkout-api"],
                assigned_to: null,
                acknowledged_by: null,
                resolved_by: null,
                alert_count: 2,
                firing_alert_count: 2,
                first_triggered_at: new Date().toISOString(),
                last_alert_at: new Date().toISOString(),
                acknowledged_at: null,
                resolved_at: null,
                auto_resolve_enabled: true,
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

    // 1. Service Health overview displays environments, active alerts, & highest incident severity
    const rSvc = renderWithProviders(<ServicesPage />);
    await waitFor(() => {
      expect(screen.getByText("Checkout API")).toBeInTheDocument();
      expect(screen.getByText("prod")).toBeInTheDocument();
      expect(screen.getByText("P1")).toBeInTheDocument();
      expect(screen.getByText("3 active alerts")).toBeInTheDocument();
    });
    rSvc.unmount();

    // 2. Incident Queue displays service/environment and supports service filter
    const rInc = renderWithProviders(<IncidentQueuePage />);
    await waitFor(() => {
      expect(screen.getByText("Payment Gateway Failure")).toBeInTheDocument();
      expect(screen.getByText("prod")).toBeInTheDocument();
    });
    fireEvent.change(screen.getByLabelText("Filter by service"), {
      target: { value: "svc-checkout" },
    });
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("service_id=svc-checkout"),
        expect.any(Object),
      ),
    );
    rInc.unmount();

    // 3. Incident Detail confirms Acknowledge and displays API failure clearly
    const rDet = renderWithProviders(<IncidentDetailView incidentId="inc-err" />);
    await waitFor(() => expect(screen.getByText("Payment Gateway Failure")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: /Acknowledge/i }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm Acknowledge" }));
    await waitFor(() =>
      expect(screen.getByText(/Insufficient permissions for ack/i)).toBeInTheDocument(),
    );
    rDet.unmount();
  });
});
