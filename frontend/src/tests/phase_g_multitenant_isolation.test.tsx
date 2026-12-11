import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppShell } from "../components/layout/AppShell";
import { AnalyticsDashboardPage } from "../features/analytics/AnalyticsDashboardPage";
import { IncidentDetailView } from "../features/incidents/IncidentDetailView";
import { IncidentQueuePage } from "../features/incidents/IncidentQueuePage";
import { CorrelationRulesPage } from "../features/rules/CorrelationRulesPage";
import { ServicesPage } from "../features/services/ServicesPage";
import { SettingsPage } from "../features/settings/SettingsPage";
import { SilencesPage } from "../features/silences/SilencesPage";
import { useAuthStore } from "../stores/authStore";
import { useUIStore } from "../stores/uiStore";
import type { OrganizationRole, OrganizationSummary } from "../types/api";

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
}

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

const ORG_ALPHA: OrganizationSummary = {
  id: "org-alpha-g",
  name: "Alpha Cloud",
  slug: "alpha-cloud",
  status: "active",
  is_default: false,
  onboarding_completed: true,
  my_role: "org_admin",
};

const ORG_BETA: OrganizationSummary = {
  id: "org-beta-g",
  name: "Beta FinTech",
  slug: "beta-fintech",
  status: "active",
  is_default: false,
  onboarding_completed: true,
  my_role: "viewer",
};

function seedSession(org: OrganizationSummary, legacyRole: "admin" | "responder" | "viewer") {
  useAuthStore.getState().setSession(
    `jwt-${org.slug}`,
    {
      id: "user-maya-g",
      email: "maya@multi-org.io",
      full_name: "Maya MultiOrg",
      role: legacyRole,
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
      organization: org,
    },
    org,
  );
}

describe("Phase G Multi-Tenant Frontend Isolation, Workspace Switch & RBAC", () => {
  beforeEach(() => {
    FakeWebSocket.instances = [];
    vi.stubGlobal("WebSocket", FakeWebSocket as unknown as typeof WebSocket);
    useUIStore.getState().resetTenantState();
  });

  afterEach(() => {
    useAuthStore.getState().clearSession();
    useUIStore.getState().resetTenantState();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("clears TanStack Query cache, Zustand tenant state & WS subscriptions on workspace switch", async () => {
    seedSession(ORG_ALPHA, "admin");
    useAuthStore.getState().setSimulatorApiKey("itk_live_alpha_ephemeral");
    useUIStore.getState().setSelectedIncidentId("inc-alpha-1");
    useUIStore.getState().setSearchQuery("alpha-secret-search");
    useUIStore.getState().pushToast({
      eventId: "ev-alpha-1",
      title: "[P1] Alpha Outage",
      message: "Alpha checkout down",
      severity: "P1",
      incidentId: "inc-alpha-1",
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/auth/organizations")) {
          return jsonRes([ORG_ALPHA, ORG_BETA]);
        }
        if (url.includes("/auth/ws-ticket")) {
          const curOrg = useAuthStore.getState().organization?.slug ?? "alpha";
          return jsonRes({ ticket: `ticket-${curOrg}-${FakeWebSocket.instances.length + 1}`, expires_in: 60 });
        }
        if (url.includes("/auth/switch-organization")) {
          return jsonRes({
            access_token: "jwt-beta-fintech",
            token_type: "bearer",
            expires_in: 900,
            user: {
              id: "user-maya-g",
              email: "maya@multi-org.io",
              full_name: "Maya MultiOrg",
              role: "viewer",
              is_active: true,
              timezone: "UTC",
              last_login_at: null,
              created_at: new Date().toISOString(),
              organization: ORG_BETA,
            },
            organization: ORG_BETA,
          });
        }
        if (url.includes("/analytics/summary")) {
          return jsonRes({
            window_hours: 24,
            total_incidents: 0,
            open_incidents: 0,
            critical_incidents: 0,
            high_incidents: 0,
            resolved_incidents: 0,
            mtta_seconds: null,
            mttr_seconds: null,
            total_alerts: 0,
            unique_alerts: 0,
            duplicate_alerts: 0,
            total_alert_events: 0,
            deduplicated_events: 0,
            suppressed_events: 0,
            noise_reduction_ratio: 0,
            incidents_by_severity: [],
            top_noisy_alerts: [],
            service_health: [],
            alert_trends: [],
            incident_trends: [],
            recent_activity: [],
          });
        }
        if (url.includes("/incidents")) {
          return jsonRes({ items: [], total: 0, limit: 20, offset: 0 });
        }
        if (url.includes("/services")) {
          return jsonRes([]);
        }
        return jsonRes({});
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    // Pre-populate tenant-specific cache entries for Org Alpha
    qc.setQueryData(["incidents", "alpha"], { items: [{ id: "inc-alpha-1" }], total: 1 });
    qc.setQueryData(["incident", "inc-alpha-1"], { id: "inc-alpha-1", title: "Alpha Secret" });
    qc.setQueryData(["push-deliveries", "org-alpha-g"], [{ id: "del-alpha" }]);
    const clearSpy = vi.spyOn(qc, "clear");

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/incidents/inc-alpha-1"]}>
          <Routes>
            <Route element={<AppShell />}>
              <Route path="/incidents/:id" element={<div data-testid="inc-detail-marker">Alpha Incident Route</div>} />
              <Route path="/incidents" element={<div data-testid="inc-queue-marker">Incident Queue Route</div>} />
            </Route>
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(FakeWebSocket.instances.length).toBe(1));
    const wsAlpha = FakeWebSocket.instances[0];
    expect(wsAlpha.url).toContain("ticket-alpha-cloud");
    act(() => wsAlpha.triggerOpen());

    const switcher = await screen.findByLabelText("Switch organization workspace");
    await act(async () => {
      fireEvent.change(switcher, { target: { value: ORG_BETA.id } });
    });

    await waitFor(() => expect(useAuthStore.getState().organization?.id).toBe(ORG_BETA.id));
    await waitFor(() => expect(FakeWebSocket.instances.length).toBe(2));

    // Old WS closed, new WS bound to Beta ticket, stale caches + Zustand state purged
    expect(wsAlpha.readyState).toBe(FakeWebSocket.CLOSED);
    const wsBeta = FakeWebSocket.instances[1];
    expect(wsBeta.url).toContain("ticket-beta-fintech");
    expect(clearSpy).toHaveBeenCalled();
    expect(qc.getQueryData(["incidents", "alpha"])).toBeUndefined();
    expect(qc.getQueryData(["incident", "inc-alpha-1"])).toBeUndefined();
    expect(qc.getQueryData(["push-deliveries", "org-alpha-g"])).toBeUndefined();
    expect(useUIStore.getState().selectedIncidentId).toBeNull();
    expect(useUIStore.getState().searchQuery).toBe("");
    expect(useUIStore.getState().toasts).toEqual([]);
    expect(useAuthStore.getState().simulatorApiKey).toBe("");

    // Navigated away from Org Alpha entity detail URL to /incidents
    expect(screen.getByTestId("inc-queue-marker")).toBeInTheDocument();

    // Stray frame carrying org-alpha organization_id MUST be ignored on Org Beta's WebSocket
    act(() => wsBeta.triggerOpen());
    act(() => {
      wsBeta.triggerEvent({
        event_id: "cross-org-leak-1",
        type: "incident.created",
        timestamp: new Date().toISOString(),
        payload: {
          organization_id: ORG_ALPHA.id,
          incident_id: "inc-alpha-99",
          title: "Leaked Alpha Outage",
          severity: "P1",
        },
      });
    });
    expect(useUIStore.getState().toasts).toHaveLength(0);

    // Legitimate frame for Org Beta displays toast normally
    act(() => {
      wsBeta.triggerEvent({
        event_id: "legit-beta-1",
        type: "incident.created",
        timestamp: new Date().toISOString(),
        payload: {
          organization_id: ORG_BETA.id,
          incident_id: "inc-beta-1",
          title: "Beta Settlement Delay",
          severity: "P1",
        },
      });
    });
    await waitFor(() => expect(useUIStore.getState().toasts).toHaveLength(1));
    expect(useUIStore.getState().toasts[0].message).toBe("Beta Settlement Delay");
  });

  it("enforces normalized organization.my_role permissions across incident triage, rules, services, silences & settings", async () => {
    const sampleIncident = {
      id: "inc-rbac-1",
      incident_number: 201,
      title: "High checkout latency",
      summary: "p99 > 2s",
      correlation_key: "svc:checkout-api",
      status: "triggered",
      severity: "P2",
      priority_score: 75,
      service_id: null,
      service_slug: "checkout-api",
      environment: "production",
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
      alerts: [
        {
          id: "al-1",
          incident_id: "inc-rbac-1",
          fingerprint: "fp1",
          dedup_key: "dk1",
          alert_name: "LatencyHigh",
          status: "firing",
          severity: "P2",
          source: "prometheus",
          labels: { service: "checkout-api" },
          annotations: {},
          generator_url: null,
          starts_at: new Date().toISOString(),
          ends_at: null,
          occurrence_count: 1,
          duplicate_count: 0,
          is_flapping: false,
          first_seen_at: new Date().toISOString(),
          last_seen_at: new Date().toISOString(),
        },
        {
          id: "al-2",
          incident_id: "inc-rbac-1",
          fingerprint: "fp2",
          dedup_key: "dk2",
          alert_name: "CPUHigh",
          status: "firing",
          severity: "P3",
          source: "prometheus",
          labels: { service: "checkout-api" },
          annotations: {},
          generator_url: null,
          starts_at: new Date().toISOString(),
          ends_at: null,
          occurrence_count: 1,
          duplicate_count: 0,
          is_flapping: false,
          first_seen_at: new Date().toISOString(),
          last_seen_at: new Date().toISOString(),
        },
      ],
      timeline_entries: [],
      correlation_links: [],
      root_cause_hypotheses: [],
      metadata: {},
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/incidents/inc-rbac-1")) return jsonRes(sampleIncident);
        if (url.includes("/incidents")) return jsonRes({ items: [sampleIncident], total: 1, limit: 20, offset: 0 });
        if (url.endsWith("/users")) {
          return jsonRes([
            {
              id: "user-eng-1",
              email: "eng@beta.io",
              full_name: "Active Engineer",
              role: "responder",
              is_active: true,
              timezone: "UTC",
              last_login_at: null,
              created_at: new Date().toISOString(),
            },
            {
              id: "user-disabled",
              email: "old@beta.io",
              full_name: "Disabled Member",
              role: "responder",
              is_active: false,
              timezone: "UTC",
              last_login_at: null,
              created_at: new Date().toISOString(),
            },
          ]);
        }
        if (url.includes("/correlation-rules")) return jsonRes([]);
        if (url.includes("/services/dependencies")) return jsonRes([]);
        if (url.includes("/services")) return jsonRes([]);
        if (url.includes("/teams")) return jsonRes([]);
        if (url.includes("/silences")) return jsonRes([]);
        if (url.includes("/analytics/summary")) {
          return jsonRes({
            window_hours: 24,
            total_incidents: 1,
            open_incidents: 1,
            critical_incidents: 0,
            high_incidents: 1,
            resolved_incidents: 0,
            mtta_seconds: null,
            mttr_seconds: null,
            total_alerts: 2,
            unique_alerts: 2,
            duplicate_alerts: 0,
            total_alert_events: 2,
            deduplicated_events: 0,
            suppressed_events: 0,
            noise_reduction_ratio: 0,
            incidents_by_severity: [],
            top_noisy_alerts: [],
            service_health: [],
            alert_trends: [],
            incident_trends: [],
            recent_activity: [],
          });
        }
        return jsonRes([]);
      }),
    );

    // Even if user object retains stale legacy role="admin", organization.my_role="viewer" wins!
    seedSession({ ...ORG_BETA, my_role: "viewer" as OrganizationRole }, "admin");
    const qcViewer = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { unmount } = render(
      <QueryClientProvider client={qcViewer}>
        <MemoryRouter>
          <IncidentDetailView incidentId="inc-rbac-1" />
          <CorrelationRulesPage />
          <ServicesPage />
          <SilencesPage />
          <IncidentQueuePage />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await screen.findByText("High checkout latency");
    expect(screen.queryByRole("button", { name: /^Acknowledge$/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Investigate$/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Resolve$/ })).not.toBeInTheDocument();
    expect(screen.queryByPlaceholderText(/Add investigation note/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Create Silence Window/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/Admin Provisioning/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Create Rule/i)).not.toBeInTheDocument();
    unmount();

    // Engineer role: sees incident triage + silence creation, NOT org_admin rule/service creation
    seedSession({ ...ORG_BETA, my_role: "engineer" as OrganizationRole }, "viewer");
    const qcEng = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qcEng}>
        <MemoryRouter>
          <IncidentDetailView incidentId="inc-rbac-1" />
          <SilencesPage />
          <ServicesPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await screen.findByRole("button", { name: /Acknowledge/i });
    expect(screen.getByRole("button", { name: /^Resolve$/i })).toBeInTheDocument();
    expect(screen.getByPlaceholderText(/Add investigation note/i)).toBeInTheDocument();
    expect(screen.getByPlaceholderText(/Silence title/i)).toBeInTheDocument();
    expect(screen.queryByPlaceholderText("Service slug (e.g. billing-api)")).not.toBeInTheDocument();
    // Inactive members must not appear in assignee dropdown
    await screen.findByText("Active Engineer (responder)");
    expect(screen.queryByText(/Disabled Member/i)).not.toBeInTheDocument();
  });

  it("renders organization-scoped recurring issues, RCA summaries, severity trends & push delivery history", async () => {
    seedSession(ORG_ALPHA, "admin");
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/analytics/summary")) {
          return jsonRes({
            window_hours: 24,
            total_incidents: 4,
            open_incidents: 2,
            critical_incidents: 1,
            high_incidents: 1,
            resolved_incidents: 2,
            mtta_seconds: 90,
            mttr_seconds: 420,
            total_alerts: 6,
            unique_alerts: 4,
            duplicate_alerts: 2,
            total_alert_events: 14,
            deduplicated_events: 8,
            suppressed_events: 0,
            noise_reduction_ratio: 57.1,
            incidents_by_severity: [{ key: "P1", count: 1 }, { key: "P2", count: 1 }],
            top_noisy_alerts: [{ key: "CheckoutLatencyHigh", count: 10 }],
            service_health: [],
            alert_trends: [],
            incident_trends: [],
            recent_activity: [],
            recurring_issues: [
              {
                correlation_key: "svc:checkout-api:prod",
                title: "CheckoutLatencyHigh on checkout-api",
                service_slug: "checkout-api",
                incident_count: 3,
                open_count: 1,
                total_alert_hits: 11,
                highest_severity: "P1",
                last_seen_at: new Date().toISOString(),
              },
            ],
            severity_trends: [{ bucket: "14:00", p1: 1, p2: 2, p3: 1, p4: 0 }],
            root_cause_summaries: [
              {
                category: "infrastructure_saturation",
                label: "Infrastructure / Resource Saturation",
                incident_count: 3,
                percentage: 75.0,
                sample_title: "CheckoutLatencyHigh on checkout-api",
                methodology: "rule_based_heuristic",
              },
            ],
          });
        }
        if (url.includes("/organizations/current")) {
          return jsonRes({
            ...ORG_ALPHA,
            profile: {},
            settings: {
              correlation_window_seconds: 1800,
              auto_resolve_grace_seconds: 60,
              alert_retention_days: 30,
              slack_notifications_enabled: true,
              webpush_enabled: true,
            },
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
          });
        }
        if (url.includes("/push/vapid-public-key")) return jsonRes({ public_key: "pub", enabled: true });
        if (url.includes("/push/subscriptions")) return jsonRes([]);
        if (url.includes("/push/deliveries")) {
          return jsonRes([
            {
              id: "pdel-1",
              incident_id: "inc-alpha-1",
              status: "sent",
              dedup_tag: "webpush:inc-alpha-1:created:P1",
              attempt_count: 1,
              error_message: null,
              sent_at: new Date().toISOString(),
            },
          ]);
        }
        return jsonRes({});
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AnalyticsDashboardPage />
          <SettingsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await screen.findByText("Recurring Issue Clusters");
    expect(screen.getAllByText("CheckoutLatencyHigh on checkout-api").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("3 incident(s)")).toBeInTheDocument();
    expect(screen.getByText("Infrastructure / Resource Saturation")).toBeInTheDocument();
    expect(screen.getByText("Rule-based correlation classes")).toBeInTheDocument();
    expect(screen.getByText("Severity Trends Over Time (P1–P4)")).toBeInTheDocument();

    const deliverySection = await screen.findByTestId("push-delivery-history");
    expect(deliverySection).toHaveTextContent("webpush:inc-alpha-1:created:P1");
    expect(deliverySection).toHaveTextContent("Delivered");
  });
});
