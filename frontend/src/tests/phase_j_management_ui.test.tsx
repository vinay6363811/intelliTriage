import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { FoundationStatusPage } from "../features/foundation/FoundationStatusPage";
import { IncidentDetailView } from "../features/incidents/IncidentDetailView";
import { IntegrationsPage } from "../features/integrations/IntegrationsPage";
import { ServicesPage } from "../features/services/ServicesPage";
import { UsersAccessPage } from "../features/users/UsersAccessPage";
import { useAuthStore } from "../stores/authStore";
import { useUIStore } from "../stores/uiStore";
import type { OrganizationRole } from "../types/api";

function seedOrgSession(myRole: OrganizationRole, legacyRole: "admin" | "responder" | "viewer" = "admin") {
  useAuthStore.getState().setSession(
    "jwt-phase-j",
    {
      id: "user-admin-1",
      email: "admin@alpha.io",
      full_name: "Alpha Admin",
      role: legacyRole,
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
    },
    {
      id: "org-alpha-1",
      name: "Alpha Cloud",
      slug: "alpha-cloud",
      status: "active",
      is_default: false,
      onboarding_completed: true,
      my_role: myRole,
    },
  );
}

function renderWithQuery(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

function jsonResponse(body: unknown, status = 200) {
  return new Response(body === null ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Stage J.2 Management UI, Escalation Status & Legacy Labelling", () => {
  afterEach(() => {
    useAuthStore.getState().clearSession();
    useUIStore.getState().setOffline(false);
    vi.restoreAllMocks();
  });

  it("supports Services, Teams/Rosters, Dependencies, and Escalation Policies CRUD for org_admin", async () => {
    seedOrgSession("org_admin", "admin");

    const calls: Array<{ url: string; method: string; body?: unknown }> = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      const body =
        typeof init?.body === "string" && init.body.length > 0 ? JSON.parse(init.body) : undefined;
      calls.push({ url, method, body });

      if (url.endsWith("/services") && method === "GET") {
        return jsonResponse([
          {
            id: "svc-checkout",
            slug: "checkout-api",
            name: "Checkout API",
            description: "Handles orders",
            owner_team_id: "team-sre",
            escalation_policy_id: "pol-p1",
            default_severity: "P1",
            created_at: new Date().toISOString(),
          },
          {
            id: "svc-db",
            slug: "postgres-primary",
            name: "Postgres Primary",
            description: null,
            owner_team_id: null,
            escalation_policy_id: null,
            default_severity: "P1",
            created_at: new Date().toISOString(),
          },
        ]);
      }
      if (url.includes("/services/svc-checkout") && method === "PATCH") {
        return jsonResponse({
          id: "svc-checkout",
          slug: "checkout-api",
          name: body?.name ?? "Checkout API v2",
          description: body?.description ?? null,
          owner_team_id: body?.owner_team_id ?? null,
          escalation_policy_id: body?.escalation_policy_id ?? null,
          default_severity: body?.default_severity ?? "P1",
          created_at: new Date().toISOString(),
        });
      }
      if (url.includes("/services/svc-db") && method === "DELETE") {
        return new Response(null, { status: 204 });
      }
      if (url.endsWith("/services/dependencies") && method === "GET") {
        return jsonResponse([
          {
            id: "dep-1",
            service_id: "svc-checkout",
            depends_on_service_id: "svc-db",
            dependency_type: "hard",
          },
        ]);
      }
      if (url.endsWith("/services/dependencies") && method === "POST") {
        return jsonResponse(
          {
            id: "dep-2",
            service_id: body.service_id,
            depends_on_service_id: body.depends_on_service_id,
            dependency_type: body.dependency_type,
          },
          201,
        );
      }
      if (url.includes("/services/dependencies/dep-1") && method === "DELETE") {
        return new Response(null, { status: 204 });
      }
      if (url.endsWith("/teams") && method === "GET") {
        return jsonResponse([
          {
            id: "team-sre",
            name: "Core SRE",
            slug: "core-sre",
            description: "Primary on-call rotation",
            created_at: new Date().toISOString(),
          },
        ]);
      }
      if (url.endsWith("/teams") && method === "POST") {
        return jsonResponse(
          {
            id: "team-pay",
            name: body.name,
            slug: body.slug,
            description: body.description ?? null,
            created_at: new Date().toISOString(),
          },
          201,
        );
      }
      if (url.includes("/teams/team-sre") && method === "PATCH") {
        return jsonResponse({
          id: "team-sre",
          name: body.name,
          slug: "core-sre",
          description: body.description ?? null,
          created_at: new Date().toISOString(),
        });
      }
      if (url.includes("/teams/team-sre/members") && method === "GET") {
        return jsonResponse([
          {
            team_id: "team-sre",
            user_id: "user-admin-1",
            team_role: "lead",
            email: "admin@alpha.io",
            full_name: "Alpha Admin",
            org_role: "org_admin",
          },
        ]);
      }
      if (url.includes("/teams/team-sre/members") && method === "POST") {
        return jsonResponse(
          {
            team_id: "team-sre",
            user_id: body.user_id,
            team_role: body.team_role,
            email: "eng@alpha.io",
            full_name: "Alex Engineer",
            org_role: "engineer",
          },
          201,
        );
      }
      if (url.includes("/teams/team-sre/members/user-admin-1") && method === "DELETE") {
        return new Response(null, { status: 204 });
      }
      if (url.includes("/organizations/current/members")) {
        return jsonResponse([
          {
            id: "mem-1",
            user_id: "user-admin-1",
            organization_id: "org-alpha-1",
            email: "admin@alpha.io",
            full_name: "Alpha Admin",
            role: "org_admin",
            is_active: true,
            user_is_active: true,
            joined_at: new Date().toISOString(),
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
          },
          {
            id: "mem-2",
            user_id: "user-eng-2",
            organization_id: "org-alpha-1",
            email: "eng@alpha.io",
            full_name: "Alex Engineer",
            role: "engineer",
            is_active: true,
            user_is_active: true,
            joined_at: new Date().toISOString(),
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
          },
        ]);
      }
      if (url.endsWith("/escalation-policies") && method === "GET") {
        return jsonResponse([
          {
            id: "pol-p1",
            name: "Critical P1 Policy",
            description: "Escalate from Core SRE to all responders",
            steps: [
              {
                id: "st-1",
                policy_id: "pol-p1",
                step_order: 1,
                delay_minutes: 0,
                target_type: "team",
                target_id: "team-sre",
              },
              {
                id: "st-2",
                policy_id: "pol-p1",
                step_order: 2,
                delay_minutes: 15,
                target_type: "all_responders",
                target_id: null,
              },
            ],
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
          },
        ]);
      }
      if (url.endsWith("/escalation-policies") && method === "POST") {
        return jsonResponse(
          {
            id: "pol-new",
            name: body.name,
            description: body.description ?? null,
            steps: body.steps.map((s: Record<string, unknown>, i: number) => ({
              id: `st-new-${i}`,
              policy_id: "pol-new",
              ...s,
            })),
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
          },
          201,
        );
      }
      if (url.includes("/escalation-policies/pol-p1") && method === "DELETE") {
        return new Response(null, { status: 204 });
      }
      if (url.includes("/analytics/summary")) {
        return jsonResponse({
          window_hours: 24,
          total_incidents: 0,
          open_incidents: 0,
          critical_incidents: 0,
          high_incidents: 0,
          resolved_incidents: 0,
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
      return jsonResponse([]);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithQuery(<ServicesPage />);

    // Services + owner team + linked escalation policy render cleanly
    await waitFor(() => {
      expect(screen.getByText("Checkout API")).toBeInTheDocument();
      expect(screen.getAllByText("Team: Core SRE").length).toBeGreaterThanOrEqual(2);
      expect(screen.getByText("Escalation: Critical P1 Policy")).toBeInTheDocument();
      expect(screen.getByText("Step 1 • Immediate (0m)")).toBeInTheDocument();
      expect(screen.getByText("Step 2 • +15m delay")).toBeInTheDocument();
    });

    // Edit existing service
    fireEvent.click(screen.getByLabelText("Edit service checkout-api"));
    fireEvent.change(screen.getByLabelText("Edit name for checkout-api"), {
      target: { value: "Checkout API v2" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save Service" }));
    await waitFor(() =>
      expect(calls).toContainEqual(
        expect.objectContaining({
          url: "/api/v1/services/svc-checkout",
          method: "PATCH",
        }),
      ),
    );

    // Delete second service via confirmation button
    fireEvent.click(screen.getByLabelText("Delete service postgres-primary"));
    fireEvent.click(screen.getByLabelText("Confirm delete service postgres-primary"));
    await waitFor(() =>
      expect(calls).toContainEqual(
        expect.objectContaining({
          url: "/api/v1/services/svc-db",
          method: "DELETE",
        }),
      ),
    );

    // Remove existing dependency edge & verify self-dependency exclusion in selector
    fireEvent.click(screen.getByLabelText("Remove dependency checkout-api to postgres-primary"));
    await waitFor(() =>
      expect(calls).toContainEqual(
        expect.objectContaining({
          url: "/api/v1/services/dependencies/dep-1",
          method: "DELETE",
        }),
      ),
    );
    const srcSelect = screen.getByLabelText("Dependency source service");
    fireEvent.change(srcSelect, { target: { value: "svc-checkout" } });
    const dstSelect = screen.getByLabelText("Dependency target service");
    expect(dstSelect.querySelector('option[value="svc-checkout"]')).toBeNull();

    // Expand On-Call Team Roster, add org member & edit team
    fireEvent.click(screen.getByRole("button", { name: /^Core SRE/i }));
    await waitFor(() => expect(screen.getByText("Alpha Admin")).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText("Select user for Core SRE"), {
      target: { value: "user-eng-2" },
    });
    fireEvent.change(screen.getByLabelText("Team role for Core SRE"), {
      target: { value: "lead" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() =>
      expect(calls).toContainEqual(
        expect.objectContaining({
          url: "/api/v1/teams/team-sre/members",
          method: "POST",
          body: { user_id: "user-eng-2", team_role: "lead" },
        }),
      ),
    );

    // Create multi-step escalation policy with validation & Add Step
    fireEvent.click(screen.getByRole("button", { name: /New Policy/i }));
    fireEvent.change(screen.getByPlaceholderText(/Policy name/i), {
      target: { value: "Billing Escalation" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Add Step/i }));
    fireEvent.change(screen.getByLabelText("Step 2 delay minutes"), {
      target: { value: "10" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create Policy" }));
    await waitFor(() =>
      expect(calls).toContainEqual(
        expect.objectContaining({
          url: "/api/v1/escalation-policies",
          method: "POST",
          body: expect.objectContaining({
            name: "Billing Escalation",
            steps: [
              expect.objectContaining({ step_order: 1, target_type: "team", target_id: "team-sre" }),
              expect.objectContaining({ step_order: 2, delay_minutes: 10, target_type: "all_responders", target_id: null }),
            ],
          }),
        }),
      ),
    );
  });

  it("hides admin mutation buttons on ServicesPage for engineers and viewers", async () => {
    seedOrgSession("engineer", "responder");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse([])),
    );

    renderWithQuery(<ServicesPage />);
    await waitFor(() => expect(screen.getByText(/Registered Services/i)).toBeInTheDocument());

    expect(screen.queryByRole("button", { name: "Add Service" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /New Team/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /New Policy/i })).not.toBeInTheDocument();
  });

  it("displays escalation step, countdown, and acknowledged-stopped state on IncidentDetailView", async () => {
    seedOrgSession("engineer", "responder");
    let currentStatus: "triggered" | "acknowledged" = "triggered";
    const nextEscIso = new Date(Date.now() + 10 * 60_000).toISOString();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/incidents/inc-esc")) {
          return jsonResponse({
            id: "inc-esc",
            incident_number: 42,
            title: "Database Connection Pool Starvation",
            summary: null,
            correlation_key: "svc:postgres-primary",
            status: currentStatus,
            severity: "P1",
            priority_score: 100,
            service_id: "svc-checkout",
            assigned_to: null,
            acknowledged_by: null,
            resolved_by: null,
            alert_count: 1,
            firing_alert_count: 1,
            first_triggered_at: new Date().toISOString(),
            last_alert_at: new Date().toISOString(),
            acknowledged_at: currentStatus === "acknowledged" ? new Date().toISOString() : null,
            resolved_at: null,
            auto_resolve_enabled: true,
            escalation_step: 1,
            next_escalation_at: currentStatus === "triggered" ? nextEscIso : null,
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
            alerts: [],
            correlation_links: [],
            root_cause_hypotheses: [],
            timeline_entries: [
              {
                id: "tl-1",
                incident_id: "inc-esc",
                actor_user_id: null,
                actor_type: "system",
                action: "policy_escalated",
                details: { step_order: 1 },
                comment: "Escalated to Core SRE",
                created_at: new Date().toISOString(),
              },
            ],
            metadata: {},
          });
        }
        if (url.endsWith("/services")) {
          return jsonResponse([
            {
              id: "svc-checkout",
              slug: "checkout-api",
              name: "Checkout API",
              description: null,
              owner_team_id: null,
              escalation_policy_id: "pol-p1",
              default_severity: "P1",
              created_at: new Date().toISOString(),
            },
          ]);
        }
        if (url.endsWith("/escalation-policies")) {
          return jsonResponse([
            {
              id: "pol-p1",
              name: "Critical P1 Policy",
              description: null,
              steps: [
                {
                  id: "s1",
                  policy_id: "pol-p1",
                  step_order: 1,
                  delay_minutes: 0,
                  target_type: "all_responders",
                  target_id: null,
                },
                {
                  id: "s2",
                  policy_id: "pol-p1",
                  step_order: 2,
                  delay_minutes: 10,
                  target_type: "all_responders",
                  target_id: null,
                },
              ],
              created_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
            },
          ]);
        }
        if (url.includes("/acknowledge")) {
          currentStatus = "acknowledged";
          return jsonResponse({ id: "inc-esc", status: "acknowledged" });
        }
        return jsonResponse([]);
      }),
    );

    renderWithQuery(<IncidentDetailView incidentId="inc-esc" />);
    await waitFor(() => {
      expect(screen.getByText("Escalation Status")).toBeInTheDocument();
      expect(screen.getByText("Pending next step")).toBeInTheDocument();
      expect(screen.getByText("(Critical P1 Policy)")).toBeInTheDocument();
      expect(screen.getByText("Step 1 / 2")).toBeInTheDocument();
      expect(screen.getByText("1 dispatched")).toBeInTheDocument();
    });

    // Acknowledge clears scheduled escalation & updates panel state to Acknowledged (stopped)
    fireEvent.click(screen.getByRole("button", { name: /Acknowledge/i }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm Acknowledge" }));
    await waitFor(() => {
      expect(screen.getByText("Acknowledged (stopped)")).toBeInTheDocument();
      expect(screen.getByText("Cleared")).toBeInTheDocument();
    });
  });

  it("renders clear legacy compatibility labels on IntegrationsPage, UsersAccessPage, and FoundationStatusPage", async () => {
    seedOrgSession("org_admin", "admin");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse([])),
    );

    const rInt = renderWithQuery(<IntegrationsPage />);
    fireEvent.click(screen.getByRole("button", { name: /^API Keys$/i }));
    expect(screen.getByText("Legacy Compatibility")).toBeInTheDocument();
    rInt.unmount();

    const rUsers = renderWithQuery(<UsersAccessPage />);
    await waitFor(() => expect(screen.getByText("Legacy Directory")).toBeInTheDocument());
    rUsers.unmount();

    const rFound = render(<FoundationStatusPage />);
    expect(screen.getByText("Legacy Foundation Probe")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Alert Simulator" })).toHaveAttribute(
      "href",
      "/simulator",
    );
    rFound.unmount();
  });
});
