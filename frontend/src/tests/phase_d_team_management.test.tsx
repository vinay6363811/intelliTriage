import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppShell } from "../components/layout/AppShell";
import { AcceptInvitePage } from "../features/auth/AcceptInvitePage";
import { UsersAccessPage } from "../features/users/UsersAccessPage";
import { useAuthStore } from "../stores/authStore";

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function renderWithQuery(ui: React.ReactElement, initialEntries: string[] = ["/"]) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={initialEntries}>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Phase D Organization Team Invitations, Roles, Removal & Switching UI", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    useAuthStore.getState().clearSession();
  });

  afterEach(() => {
    useAuthStore.getState().clearSession();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("supports inviting members, revoking invites, role changes, last-admin errors & removal confirm", async () => {
    const orgSummary = {
      id: "org-alpha-1",
      name: "Alpha Ops",
      slug: "alpha-ops",
      status: "active",
      is_default: false,
      onboarding_completed: true,
      my_role: "org_admin",
    };

    useAuthStore.getState().setSession(
      "alpha-jwt",
      {
        id: "user-alice",
        email: "alice@alpha.io",
        full_name: "Alice Admin",
        role: "admin",
        is_active: true,
        timezone: "UTC",
        last_login_at: null,
        created_at: new Date().toISOString(),
        organization: orgSummary,
      },
      orgSummary,
    );

    const membersState = [
      {
        id: "mem-alice",
        user_id: "user-alice",
        organization_id: "org-alpha-1",
        email: "alice@alpha.io",
        full_name: "Alice Admin",
        role: "org_admin",
        is_active: true,
        user_is_active: true,
        joined_at: new Date().toISOString(),
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      },
      {
        id: "mem-bob",
        user_id: "user-bob",
        organization_id: "org-alpha-1",
        email: "bob@alpha.io",
        full_name: "Bob Engineer",
        role: "engineer",
        is_active: true,
        user_is_active: true,
        joined_at: new Date().toISOString(),
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      },
    ];
    let removedMembershipId: string | null = null;
    let revokedInviteId: string | null = null;
    let updatedRolePayload: Record<string, unknown> | null = null;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method || "GET";
        if (url.endsWith("/organizations/current/members")) {
          return jsonRes(membersState);
        }
        if (url.includes("/organizations/current/members/mem-alice") && method === "PATCH") {
          return jsonRes(
            {
              code: "conflict",
              message: "Cannot demote, deactivate, or remove the last active organization administrator",
            },
            409,
          );
        }
        if (url.includes("/organizations/current/members/mem-bob") && method === "PATCH") {
          updatedRolePayload = JSON.parse(String(init?.body || "{}"));
          return jsonRes({ ...membersState[1], role: String(updatedRolePayload?.role || "viewer") });
        }
        if (url.includes("/organizations/current/members/mem-bob") && method === "DELETE") {
          removedMembershipId = "mem-bob";
          return new Response(null, { status: 204 });
        }
        if (url.endsWith("/organizations/current/invitations") && method === "GET") {
          return jsonRes([
            {
              id: "inv-pending-1",
              organization_id: "org-alpha-1",
              email: "pending@alpha.io",
              role: "viewer",
              status: "pending",
              expires_at: new Date(Date.now() + 86400_000).toISOString(),
              created_at: new Date().toISOString(),
            },
          ]);
        }
        if (url.endsWith("/organizations/current/invitations") && method === "POST") {
          return jsonRes(
            {
              invitation: {
                id: "inv-new-2",
                organization_id: "org-alpha-1",
                email: "new.sre@alpha.io",
                role: "engineer",
                status: "pending",
                expires_at: new Date(Date.now() + 86400_000).toISOString(),
                created_at: new Date().toISOString(),
              },
              email_sent: false,
              delivery_mode: "manual_dev_preview",
              message: "No SMTP email provider is configured on this server; no invitation email was sent.",
              dev_invitation_token: "dev-invite-token-12345678",
              invite_path: "/accept-invite?token=dev-invite-token-12345678",
            },
            201,
          );
        }
        if (url.includes("/organizations/current/invitations/inv-pending-1") && method === "DELETE") {
          revokedInviteId = "inv-pending-1";
          return new Response(null, { status: 204 });
        }
        if (url.endsWith("/users")) {
          return jsonRes([]);
        }
        if (url.includes("/audit-logs")) {
          return jsonRes({ items: [], total: 0, limit: 25, offset: 0 });
        }
        return jsonRes({});
      }),
    );

    renderWithQuery(<UsersAccessPage />);

    expect(await screen.findByTestId("org-members-section")).toBeInTheDocument();
    expect(screen.getByTestId("org-member-row-bob@alpha.io")).toBeInTheDocument();

    // Create invitation -> shows honest non-SMTP warning & dev token
    fireEvent.change(screen.getByLabelText("Invite employee email"), {
      target: { value: "new.sre@alpha.io" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Send Invitation/i }));
    expect(await screen.findByTestId("invitation-created-preview")).toHaveTextContent(
      "dev-invite-token-12345678",
    );

    // Revoke existing pending invitation
    fireEvent.click(screen.getByRole("button", { name: /Revoke Invitation/i }));
    await waitFor(() => expect(revokedInviteId).toBe("inv-pending-1"));

    // Demoting sole org_admin triggers last-admin conflict error banner
    fireEvent.change(screen.getByLabelText("Organization role for alice@alpha.io"), {
      target: { value: "viewer" },
    });
    expect(await screen.findByTestId("member-mutation-error")).toHaveTextContent(
      /last active organization administrator/i,
    );

    // Change Bob's role -> engineer to viewer
    fireEvent.change(screen.getByLabelText("Organization role for bob@alpha.io"), {
      target: { value: "viewer" },
    });
    await waitFor(() => expect(updatedRolePayload).toEqual({ role: "viewer" }));

    // Remove Bob requires two-step confirmation
    fireEvent.click(screen.getByRole("button", { name: "Remove bob@alpha.io" }));
    expect(await screen.findByTestId("confirm-remove-bar-bob@alpha.io")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Confirm Remove" }));
    await waitFor(() => expect(removedMembershipId).toBe("mem-bob"));
  });

  it("handles AcceptInvitePage for both new employee registration and existing user joining", async () => {
    // Part 1: New employee registration
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/auth/invitations/preview")) {
          return jsonRes({
            valid: true,
            email: "new.hire@beta.io",
            role: "engineer",
            organization_id: "org-beta-1",
            organization_name: "Beta Telemetry",
            organization_slug: "beta-telemetry",
            expires_at: new Date(Date.now() + 86400_000).toISOString(),
            existing_user_exists: false,
          });
        }
        if (url.endsWith("/auth/invitations/accept")) {
          return jsonRes({
            accepted: true,
            linked_existing_user: false,
            message: "Joined workspace 'Beta Telemetry' as engineer.",
            user_id: "u-new-1",
            email: "new.hire@beta.io",
            full_name: "Aarav Mehta",
            role: "engineer",
            organization_id: "org-beta-1",
            organization_name: "Beta Telemetry",
            organization_slug: "beta-telemetry",
          });
        }
        return jsonRes({});
      }),
    );

    const firstRender = renderWithQuery(
      <Routes>
        <Route path="/accept-invite" element={<AcceptInvitePage />} />
      </Routes>,
      ["/accept-invite?token=invite-new-employee-token-123456"],
    );

    expect(await screen.findByTestId("invite-preview-card")).toHaveTextContent("Beta Telemetry");
    fireEvent.change(screen.getByLabelText("Your Full Name"), {
      target: { value: "Aarav Mehta" },
    });
    fireEvent.change(screen.getByLabelText("Create Password"), {
      target: { value: "StrongHire!Pass123" },
    });
    fireEvent.change(screen.getByLabelText("Confirm Password"), {
      target: { value: "StrongHire!Pass123" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Create Account & Join Organization/i }));
    expect(await screen.findByTestId("invite-accepted-panel")).toHaveTextContent("Beta Telemetry");
    firstRender.unmount();

    // Part 2: Existing user joining second workspace verifies existing password
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/auth/invitations/preview")) {
          return jsonRes({
            valid: true,
            email: "elena@alpha.io",
            role: "viewer",
            organization_id: "org-gamma-1",
            organization_name: "Gamma Cloud",
            organization_slug: "gamma-cloud",
            expires_at: new Date(Date.now() + 86400_000).toISOString(),
            existing_user_exists: true,
          });
        }
        if (url.endsWith("/auth/invitations/accept")) {
          return jsonRes({
            accepted: true,
            linked_existing_user: true,
            message: "Joined workspace 'Gamma Cloud' as viewer.",
            user_id: "u-elena",
            email: "elena@alpha.io",
            full_name: "Elena Engineer",
            role: "viewer",
            organization_id: "org-gamma-1",
            organization_name: "Gamma Cloud",
            organization_slug: "gamma-cloud",
          });
        }
        return jsonRes({});
      }),
    );

    renderWithQuery(
      <Routes>
        <Route path="/accept-invite" element={<AcceptInvitePage />} />
      </Routes>,
      ["/accept-invite?token=invite-existing-user-token-123456"],
    );

    expect(await screen.findByLabelText("Existing Account Password")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Existing Account Password"), {
      target: { value: "ElenaExisting!Pass1" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Join Gamma Cloud/i }));
    expect(await screen.findByTestId("invite-accepted-panel")).toHaveTextContent("Gamma Cloud");
  });

  it("renders workspace switcher in AppShell for multi-org users and switches tenant context", async () => {
    const orgAlpha = {
      id: "org-alpha",
      name: "Alpha Ops",
      slug: "alpha-ops",
      status: "active",
      is_default: false,
      onboarding_completed: true,
      my_role: "engineer",
    };
    const orgBeta = {
      id: "org-beta",
      name: "Beta Cloud",
      slug: "beta-cloud",
      status: "active",
      is_default: false,
      onboarding_completed: true,
      my_role: "viewer",
    };

    useAuthStore.getState().setSession(
      "alpha-jwt",
      {
        id: "u-elena",
        email: "elena@alpha.io",
        full_name: "Elena",
        role: "responder",
        is_active: true,
        timezone: "UTC",
        last_login_at: null,
        created_at: new Date().toISOString(),
        organization: orgAlpha,
      },
      orgAlpha,
    );

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/auth/organizations")) {
          return jsonRes([orgAlpha, orgBeta]);
        }
        if (url.endsWith("/auth/switch-organization")) {
          return jsonRes({
            access_token: "beta-jwt",
            token_type: "bearer",
            expires_in: 900,
            user: {
              id: "u-elena",
              email: "elena@alpha.io",
              full_name: "Elena",
              role: "viewer",
              is_active: true,
              timezone: "UTC",
              last_login_at: null,
              created_at: new Date().toISOString(),
              organization: orgBeta,
            },
            organization: orgBeta,
          });
        }
        if (url.endsWith("/auth/ws-ticket")) {
          return jsonRes({ ticket: "ws-t-1", expires_in: 30 });
        }
        return jsonRes({});
      }),
    );

    renderWithQuery(
      <Routes>
        <Route path="/" element={<AppShell />}>
          <Route index element={<div>Home</div>} />
        </Route>
      </Routes>,
    );

    const switcher = await screen.findByLabelText("Switch organization workspace");
    fireEvent.change(switcher, { target: { value: "org-beta" } });

    await waitFor(() => {
      expect(useAuthStore.getState().organization?.id).toBe("org-beta");
      expect(useAuthStore.getState().user?.role).toBe("viewer");
      expect(useAuthStore.getState().accessToken).toBe("beta-jwt");
    });
  });
});
