import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppShell } from "../components/layout/AppShell";
import { AlertExplorerPage } from "../features/alerts/AlertExplorerPage";
import { OverviewDashboardPage } from "../features/dashboard/OverviewDashboardPage";
import { IncidentDetailView } from "../features/incidents/IncidentDetailView";
import { IncidentQueuePage } from "../features/incidents/IncidentQueuePage";
import { ServicesPage } from "../features/services/ServicesPage";
import { useAuthStore } from "../stores/authStore";
import { useUIStore } from "../stores/uiStore";

class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readonly url: string;
  readyState = FakeWebSocket.CONNECTING;
  sent: string[] = [];
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.(new CloseEvent("close"));
  }

  triggerOpen() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.(new Event("open"));
  }

  triggerEvent(envelope: unknown) {
    this.onmessage?.(new MessageEvent("message", { data: JSON.stringify(envelope) }));
  }

  triggerRawMessage(raw: string) {
    this.onmessage?.(new MessageEvent("message", { data: raw }));
  }
}

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function RealtimeShell({ children }: { children?: React.ReactNode }) {
  return (
    <>
      <AppShell />
      {children ?? <div>Workspace Body</div>}
    </>
  );
}

describe("Phase 6 Real-Time WebSocket Updates", () => {
  let ticketCounter = 0;

  beforeEach(() => {
    FakeWebSocket.instances = [];
    ticketCounter = 0;
    vi.stubGlobal("WebSocket", FakeWebSocket as unknown as typeof WebSocket);
    useAuthStore.getState().setSession("phase6-jwt", {
      id: "user-p6",
      email: "responder@intellitriage.local",
      full_name: "On-Call Responder",
      role: "responder",
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
    });
    useUIStore.getState().setSearchQuery("");
    useUIStore.getState().setStatusFilter([]);
    useUIStore.getState().setSeverityFilter([]);
    useUIStore.getState().setSelectedIncidentId(null);
    useUIStore.getState().setWsStatus("disconnected", 0);
  });

  afterEach(() => {
    useAuthStore.getState().clearSession();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("handles connection lifecycle, malformed messages, duplicate connect guard, and reconnects", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/auth/ws-ticket")) {
          ticketCounter += 1;
          return jsonRes({ ticket: `ticket-${ticketCounter}`, expires_in: 60 });
        }
        return jsonRes({});
      }),
    );

    let incidentProbeFetches = 0;
    function IncidentProbe() {
      useQuery({
        queryKey: ["incident", "inc-dup"],
        queryFn: async () => {
          incidentProbeFetches += 1;
          return { id: "inc-dup", count: incidentProbeFetches };
        },
      });
      return null;
    }

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    const { unmount } = render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <RealtimeShell>
            <IncidentProbe />
          </RealtimeShell>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(FakeWebSocket.instances.length).toBe(1));
    await waitFor(() => expect(incidentProbeFetches).toBe(1));
    expect(screen.getByText("Connecting")).toBeInTheDocument();

    const sock1 = FakeWebSocket.instances[0];
    expect(sock1.onmessage).toBeTypeOf("function");
    act(() => {
      sock1.triggerOpen();
    });
    await waitFor(() => expect(screen.getByText("Live WS")).toBeInTheDocument());

    // Firing browser 'online' while already OPEN must NOT create a duplicate WebSocket
    act(() => {
      window.dispatchEvent(new Event("online"));
    });
    expect(FakeWebSocket.instances.length).toBe(1);

    // Wait for the online-handler invalidation refetch to settle, then verify malformed payloads do not trigger refetches
    await waitFor(() => expect(incidentProbeFetches).toBe(2));
    const settledFetches = incidentProbeFetches;
    const beforeMalformedTs = useUIStore.getState().lastWsEventAt;
    act(() => {
      sock1.triggerRawMessage("{malformed-json");
      sock1.triggerEvent({ missing_type: true });
    });
    expect(incidentProbeFetches).toBe(settledFetches);
    expect(useUIStore.getState().lastWsEventAt).toBe(beforeMalformedTs);

    // Duplicate event_id only processes once -> exactly +1 refetch on ["incident", "inc-dup"]
    expect(sock1.onmessage).toBeTypeOf("function");
    expect(sock1.readyState).toBe(FakeWebSocket.OPEN);
    const dupTs = "2026-12-11T10:15:00.000Z";
    act(() => {
      sock1.triggerEvent({
        event_id: "dup-ev-1",
        type: "alert.deduplicated",
        timestamp: dupTs,
        payload: { incident_id: "inc-dup", alert_id: "al-dup", severity: "P2" },
      });
      sock1.triggerEvent({
        event_id: "dup-ev-1",
        type: "alert.deduplicated",
        timestamp: "2026-12-11T10:15:05.000Z",
        payload: { incident_id: "inc-dup", alert_id: "al-dup", severity: "P2" },
      });
    });
    expect(useUIStore.getState().lastWsEventAt).toBe(dupTs);
    await waitFor(() => expect(incidentProbeFetches).toBe(settledFetches + 1));

    // Unexpected close triggers exponential backoff Reconnecting state & creates fresh socket
    act(() => {
      sock1.close();
    });
    await waitFor(() => expect(screen.getByText(/Reconnecting/)).toBeInTheDocument());

    await waitFor(() => expect(FakeWebSocket.instances.length).toBe(2), { timeout: 3500 });
    const sock2 = FakeWebSocket.instances[1];
    expect(sock2.url).toContain("ticket=ticket-2");
    act(() => {
      sock2.triggerOpen();
    });
    await waitFor(() => expect(screen.getByText("Live WS")).toBeInTheDocument());

    // Unmount closes socket and resets status to Disconnected
    unmount();
    expect(sock2.readyState).toBe(FakeWebSocket.CLOSED);
    expect(useUIStore.getState().wsStatus).toBe("disconnected");
  });

  it("updates Overview Dashboard, Incident Queue (preserving filters), Incident Detail, Alert Explorer, and Service Health in real time", async () => {
    let phase = 1;
    const requestedIncidentUrls: string[] = [];
    const requestedAlertUrls: string[] = [];

    const makeAnalytics = (openInc: number, critInc: number, health: "critical" | "healthy") => ({
      window_hours: 24,
      total_incidents: 1,
      open_incidents: openInc,
      critical_incidents: critInc,
      high_incidents: 0,
      warning_incidents: 0,
      info_incidents: 0,
      resolved_incidents: openInc === 0 ? 1 : 0,
      mtta_seconds: 15,
      mttr_seconds: 60,
      total_alerts: phase === 1 ? 1 : 3,
      active_alerts: openInc === 0 ? 0 : 1,
      unique_alerts: 1,
      duplicate_alerts: phase === 1 ? 0 : 2,
      total_alert_events: phase === 1 ? 1 : 3,
      deduplicated_events: phase === 1 ? 0 : 2,
      suppressed_events: 0,
      noise_reduction_ratio: phase === 1 ? 0 : 66.7,
      incidents_by_severity: [{ key: "P1", count: 1 }],
      top_noisy_alerts: [{ key: "Checkout5xxSurge", count: 3 }],
      service_health: [
        {
          service_id: "svc-checkout",
          slug: "checkout-api",
          name: "Checkout API",
          default_severity: "P1",
          open_incidents: openInc,
          critical_incidents: critInc,
          high_incidents: 0,
          warning_incidents: 0,
          info_incidents: 0,
          highest_severity: openInc > 0 ? "P1" : null,
          environments: ["prod"],
          firing_alerts: openInc === 0 ? 0 : 1,
          health_status: health,
        },
      ],
      alert_trends: [],
      incident_trends: [],
      recent_activity: [],
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/auth/ws-ticket")) {
          ticketCounter += 1;
          return jsonRes({ ticket: `live-t-${ticketCounter}`, expires_in: 60 });
        }
        if (url.includes("/analytics/summary")) {
          const data =
            phase === 1
              ? makeAnalytics(1, 0, "critical")
              : phase === 2
                ? makeAnalytics(1, 1, "critical")
                : makeAnalytics(0, 0, "healthy");
          return jsonRes(data);
        }
        if (url.includes("/incidents/inc-live")) {
          return jsonRes({
            id: "inc-live",
            incident_number: 77,
            title: "Checkout API 5xx Surge",
            summary: "Elevated 502 responses",
            correlation_key: "checkout-api|prod|us-east-1",
            status: phase === 1 ? "triggered" : "acknowledged",
            severity: "P1",
            priority_score: 95,
            service_id: "svc-checkout",
            service_slug: "checkout-api",
            service_name: "Checkout API",
            environment: "prod",
            affected_services: ["checkout-api"],
            assigned_to: null,
            acknowledged_by: null,
            resolved_by: null,
            alert_count: 1,
            firing_alert_count: 1,
            first_triggered_at: new Date().toISOString(),
            last_alert_at: new Date().toISOString(),
            acknowledged_at: null,
            resolved_at: null,
            auto_resolve_enabled: true,
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
            alerts: [],
            timeline_entries: [],
            correlation_links: [],
            root_cause_hypotheses: [],
            metadata: { correlation_reason: "service+env+cluster" },
          });
        }
        if (url.includes("/incidents")) {
          requestedIncidentUrls.push(url);
          return jsonRes({
            items: [
              {
                id: "inc-live",
                incident_number: 77,
                title: "Checkout API 5xx Surge",
                summary: "Elevated 502 responses",
                correlation_key: "checkout-api|prod|us-east-1",
                status: phase === 1 ? "triggered" : "acknowledged",
                severity: "P1",
                priority_score: 95,
                service_id: "svc-checkout",
                service_slug: "checkout-api",
                service_name: "Checkout API",
                environment: "prod",
                assigned_to: null,
                acknowledged_by: null,
                resolved_by: null,
                alert_count: phase === 1 ? 1 : 3,
                firing_alert_count: 1,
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
          });
        }
        if (url.includes("/alerts")) {
          requestedAlertUrls.push(url);
          return jsonRes({
            items: [
              {
                id: "al-live",
                incident_id: "inc-live",
                fingerprint: "fp-live",
                dedup_key: "dk-live",
                alert_name: "Checkout5xxSurge",
                status: phase < 3 ? "firing" : "resolved",
                severity: "critical",
                source: "prometheus",
                labels: { alertname: "Checkout5xxSurge", service: "checkout-api", env: "prod" },
                annotations: { summary: "HTTP 502 rate > 5%" },
                generator_url: null,
                starts_at: new Date().toISOString(),
                ends_at: null,
                occurrence_count: phase === 1 ? 1 : 4,
                duplicate_count: phase === 1 ? 0 : 3,
                is_flapping: false,
                first_seen_at: new Date().toISOString(),
                last_seen_at: new Date().toISOString(),
              },
            ],
            total: 1,
            limit: 20,
            offset: 0,
          });
        }
        if (url.includes("/services/dependencies")) {
          return jsonRes([]);
        }
        if (url.includes("/services")) {
          return jsonRes([
            {
              id: "svc-checkout",
              slug: "checkout-api",
              name: "Checkout API",
              description: null,
              owner_team_id: null,
              escalation_policy_id: null,
              default_severity: "P1",
              created_at: new Date().toISOString(),
            },
          ]);
        }
        if (url.includes("/teams") || url.includes("/users")) {
          return jsonRes([]);
        }
        return jsonRes({});
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <RealtimeShell>
            <OverviewDashboardPage />
            <IncidentQueuePage />
            <IncidentDetailView incidentId="inc-live" />
            <AlertExplorerPage />
            <ServicesPage />
          </RealtimeShell>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(FakeWebSocket.instances.length).toBe(1));
    const sock = FakeWebSocket.instances[0];
    act(() => {
      sock.triggerOpen();
    });

    await waitFor(() => expect(screen.getAllByText(/Checkout API 5xx Surge/).length).toBeGreaterThan(0));

    // Apply search filter on IncidentQueuePage & service filter on AlertExplorerPage
    const incSearch = screen.getByPlaceholderText(/Search title, summary/i);
    fireEvent.change(incSearch, { target: { value: "checkout" } });
    const alertServiceInput = screen.getByPlaceholderText(/Service \(e\.g\. checkout-api\)/i);
    fireEvent.change(alertServiceInput, { target: { value: "checkout-api" } });

    await waitFor(() =>
      expect(requestedIncidentUrls.some((u) => u.includes("q=checkout"))).toBe(true),
    );
    await waitFor(() =>
      expect(requestedAlertUrls.some((u) => u.includes("service=checkout-api"))).toBe(true),
    );

    // Phase 2 update via WS: incident.acknowledged + alert.deduplicated
    phase = 2;
    const beforeIncCount = requestedIncidentUrls.filter((u) => u.includes("q=checkout")).length;
    const beforeAlertCount = requestedAlertUrls.filter((u) => u.includes("service=checkout-api")).length;

    act(() => {
      sock.triggerEvent({
        event_id: "ev-p2-1",
        type: "incident.acknowledged",
        timestamp: new Date().toISOString(),
        payload: {
          incident_id: "inc-live",
          service_id: "svc-checkout",
          severity: "P1",
          status: "acknowledged",
        },
      });
      sock.triggerEvent({
        event_id: "ev-p2-2",
        type: "alert.deduplicated",
        timestamp: new Date().toISOString(),
        payload: {
          alert_id: "al-live",
          incident_id: "inc-live",
          severity: "P1",
          occurrence_count: 4,
        },
      });
    });

    // Filtered Incident Queue & Alert Explorer refetch WITH active filters preserved
    await waitFor(() =>
      expect(requestedIncidentUrls.filter((u) => u.includes("q=checkout")).length).toBeGreaterThan(
        beforeIncCount,
      ),
    );
    await waitFor(() =>
      expect(requestedAlertUrls.filter((u) => u.includes("service=checkout-api")).length).toBeGreaterThan(
        beforeAlertCount,
      ),
    );
    await waitFor(() => expect(screen.getAllByText(/acknowledged/i).length).toBeGreaterThan(0));

    // Phase 3 update via WS: service.health.updated -> ServicesPage switches critical -> healthy
    phase = 3;
    act(() => {
      sock.triggerEvent({
        event_id: "ev-p3-1",
        type: "service.health.updated",
        timestamp: new Date().toISOString(),
        payload: {
          service_id: "svc-checkout",
          incident_id: "inc-live",
          severity: "P1",
          status: "resolved",
        },
      });
    });

    await waitFor(() => expect(screen.getAllByText(/healthy/i).length).toBeGreaterThan(0));
  });
});
