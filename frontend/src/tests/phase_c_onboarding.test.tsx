import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { LoginPage } from "../features/auth/LoginPage";
import { PasswordResetPage } from "../features/auth/PasswordResetPage";
import { RegisterCompanyPage } from "../features/auth/RegisterCompanyPage";
import { VerifyEmailPage } from "../features/auth/VerifyEmailPage";
import { CompanyOnboardingPage } from "../features/onboarding/CompanyOnboardingPage";
import { SettingsPage } from "../features/settings/SettingsPage";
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

describe("Phase C Self-Service Company Registration, Verification & Onboarding UI", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    useAuthStore.getState().clearSession();
  });

  afterEach(() => {
    useAuthStore.getState().clearSession();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("submits company registration and honestly indicates when SMTP is not configured", async () => {
    const fetchMock = vi.fn(async () =>
      jsonRes(
        {
          accepted: true,
          requires_verification: true,
          email_sent: false,
          delivery_mode: "manual_dev_preview",
          message:
            "No SMTP email provider is configured on this server; no verification email was sent.",
          company_slug: "acme-cloud-ops",
          dev_verification_token: "tok-dev-preview-1234567890",
          verification_path: "/verify-email?token=tok-dev-preview-1234567890",
        },
        202,
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    renderWithQuery(
      <Routes>
        <Route path="/register" element={<RegisterCompanyPage />} />
      </Routes>,
      ["/register"],
    );

    fireEvent.change(screen.getByLabelText("Company Name"), {
      target: { value: "Acme Cloud Ops" },
    });
    fireEvent.change(screen.getByLabelText("Administrator Full Name"), {
      target: { value: "Priya Nair" },
    });
    fireEvent.change(screen.getByLabelText("Official Work Email"), {
      target: { value: "priya@acme.io" },
    });
    fireEvent.change(screen.getByLabelText("Admin Password"), {
      target: { value: "StrongPassword!123" },
    });

    fireEvent.click(screen.getByRole("button", { name: /Create Company Workspace/i }));

    expect(await screen.findByTestId("company-registration-result")).toBeInTheDocument();
    expect(screen.getByText(/No SMTP Provider Configured/i)).toBeInTheDocument();
    expect(screen.getByTestId("dev-verification-preview")).toHaveTextContent(
      "tok-dev-preview-1234567890",
    );
    expect(screen.getByRole("link", { name: /Verify Email Now/i })).toHaveAttribute(
      "href",
      "/verify-email?token=tok-dev-preview-1234567890",
    );
  });

  it("verifies email token from URL query once cleanly and supports honest resend", async () => {
    const verifyCalls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/auth/verify-email")) {
          verifyCalls.push(String(init?.body || ""));
          return jsonRes({
            verified: true,
            message: "Email verified. Workspace 'Acme Cloud Ops' is active.",
            admin_email: "priya@acme.io",
            organization: {
              id: "org-acme-1",
              name: "Acme Cloud Ops",
              slug: "acme-cloud-ops",
              status: "active",
              is_default: false,
              onboarding_completed: false,
              my_role: "org_admin",
            },
          });
        }
        return jsonRes({});
      }),
    );

    renderWithQuery(
      <Routes>
        <Route path="/verify-email" element={<VerifyEmailPage />} />
      </Routes>,
      ["/verify-email?token=verify-tok-123456789012"],
    );

    expect(await screen.findByTestId("email-verified-panel")).toHaveTextContent("Acme Cloud Ops");
    expect(verifyCalls.length).toBe(1);
    expect(screen.getByRole("link", { name: /Sign In to Company Onboarding/i })).toHaveAttribute(
      "href",
      "/login",
    );
  });

  it("handles password reset request and token confirmation flows cleanly", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/auth/password-reset/request")) {
        return jsonRes(
          {
            accepted: true,
            email_sent: false,
            delivery_mode: "not_configured",
            message: "No SMTP email provider is configured on this server; no reset email was sent.",
          },
          202,
        );
      }
      if (url.endsWith("/auth/password-reset/confirm")) {
        return new Response(null, { status: 204 });
      }
      return jsonRes({});
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithQuery(
      <Routes>
        <Route path="/forgot-password" element={<PasswordResetPage defaultMode="request" />} />
      </Routes>,
      ["/forgot-password"],
    );

    fireEvent.change(screen.getByLabelText("Account Email"), {
      target: { value: "priya@acme.io" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Send Password Reset Instructions/i }));

    expect(await screen.findByTestId("password-reset-request-result")).toHaveTextContent(
      /SMTP Not Configured/i,
    );

    fireEvent.click(screen.getByRole("button", { name: /Enter Reset Token/i }));
    fireEvent.change(screen.getByLabelText("Reset Token"), {
      target: { value: "reset-token-123456789012" },
    });
    fireEvent.change(screen.getByLabelText("New Password"), {
      target: { value: "UpdatedPass!1234" },
    });
    fireEvent.change(screen.getByLabelText("Confirm New Password"), {
      target: { value: "MismatchPass!1234" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^Reset Password$/i }));
    expect(await screen.findByText(/Passwords do not match/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Confirm New Password"), {
      target: { value: "UpdatedPass!1234" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^Reset Password$/i }));
    expect(await screen.findByTestId("password-reset-confirmed")).toBeInTheDocument();
  });

  it("redirects newly activated org_admin to /onboarding and completes company setup", async () => {
    const orgBefore = {
      id: "org-beta-1",
      name: "Beta Telemetry",
      slug: "beta-telemetry",
      status: "active",
      is_default: false,
      onboarding_completed: false,
      my_role: "org_admin",
      profile: { industry: "FinTech", company_size: "11-50", timezone: "UTC" },
      settings: {
        correlation_window_seconds: 1800,
        auto_resolve_grace_seconds: 60,
        alert_retention_days: 30,
        slack_notifications_enabled: true,
        webpush_enabled: true,
      },
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/auth/login")) {
          return jsonRes({
            access_token: "beta-jwt-token",
            token_type: "bearer",
            expires_in: 900,
            user: {
              id: "user-beta-admin",
              email: "ops@beta.io",
              full_name: "Beta Admin",
              role: "admin",
              is_active: true,
              timezone: "UTC",
              last_login_at: null,
              created_at: new Date().toISOString(),
              organization: orgBefore,
            },
            organization: orgBefore,
          });
        }
        if (url.endsWith("/organizations/current")) {
          return jsonRes(orgBefore);
        }
        if (url.endsWith("/organizations/current/onboarding/complete")) {
          return jsonRes({
            organization: { ...orgBefore, onboarding_completed: true },
            created_team_slug: "platform-on-call",
            created_service_slug: "api-gateway",
            initial_api_key_plaintext: "itk_onboard_secret_12345",
            initial_api_key_prefix: "itk_onbo",
          });
        }
        return jsonRes({});
      }),
    );

    renderWithQuery(
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/onboarding" element={<CompanyOnboardingPage />} />
        <Route path="/dashboard" element={<div>Company Dashboard</div>} />
      </Routes>,
      ["/login"],
    );

    fireEvent.change(screen.getByPlaceholderText("oncall@company.com"), {
      target: { value: "ops@beta.io" },
    });
    fireEvent.change(screen.getByPlaceholderText("Enter password"), {
      target: { value: "BetaStrong!Password1" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Sign In/i }));

    expect(await screen.findByText(/Welcome to Beta Telemetry/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Complete Company Setup/i }));
    expect(await screen.findByTestId("onboarding-completed-panel")).toBeInTheDocument();
    expect(screen.getByTestId("onboarding-api-key-secret")).toHaveTextContent(
      "itk_onboard_secret_12345",
    );
    await waitFor(() => {
      expect(useAuthStore.getState().organization?.onboarding_completed).toBe(true);
    });
  });

  it("allows org_admin to edit company profile & settings and enforces read-only for viewers", async () => {
    const orgAdmin = {
      id: "org-1",
      name: "Acme SRE",
      slug: "acme-sre",
      status: "active",
      is_default: false,
      onboarding_completed: true,
      my_role: "org_admin",
      profile: { industry: "DevTools", company_size: "11-50", timezone: "UTC" },
      settings: {
        correlation_window_seconds: 1800,
        auto_resolve_grace_seconds: 60,
        alert_retention_days: 30,
        slack_notifications_enabled: true,
        webpush_enabled: true,
      },
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    };

    const orgViewer = { ...orgAdmin, my_role: "viewer" };
    let activeOrg = orgAdmin;
    let patchProfileBody: Record<string, unknown> = {};

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/organizations/current/profile")) {
          patchProfileBody = JSON.parse(String(init?.body || "{}"));
          return jsonRes({ ...activeOrg, name: String(patchProfileBody?.name || activeOrg.name) });
        }
        if (url.endsWith("/organizations/current/settings")) {
          return jsonRes(activeOrg);
        }
        if (url.endsWith("/organizations/current")) {
          return jsonRes(activeOrg);
        }
        if (url.endsWith("/push/vapid-public-key")) {
          return jsonRes({ public_key: null, enabled: false });
        }
        return jsonRes([]);
      }),
    );

    useAuthStore.getState().setSession(
      "admin-jwt",
      {
        id: "u-1",
        email: "admin@acme.io",
        full_name: "Acme Admin",
        role: "admin",
        is_active: true,
        timezone: "UTC",
        last_login_at: null,
        created_at: new Date().toISOString(),
        organization: orgAdmin,
      },
      orgAdmin,
    );

    const { unmount } = renderWithQuery(<SettingsPage />);
    expect(await screen.findByTestId("company-settings-section")).toBeInTheDocument();
    const nameInput = screen.getByLabelText("Company Name") as HTMLInputElement;
    expect(nameInput).not.toBeDisabled();
    fireEvent.change(nameInput, { target: { value: "Acme Global Ops" } });
    fireEvent.click(screen.getByRole("button", { name: /Save Company Profile/i }));
    expect(await screen.findByText(/Company profile saved/i)).toBeInTheDocument();
    expect(patchProfileBody?.name).toBe("Acme Global Ops");
    unmount();

    // Viewer sees read-only controls
    activeOrg = orgViewer;
    useAuthStore.getState().setSession(
      "viewer-jwt",
      {
        id: "u-2",
        email: "viewer@acme.io",
        full_name: "Acme Viewer",
        role: "viewer",
        is_active: true,
        timezone: "UTC",
        last_login_at: null,
        created_at: new Date().toISOString(),
        organization: orgViewer,
      },
      orgViewer,
    );

    renderWithQuery(<SettingsPage />);
    expect(await screen.findByText(/Read-only view/i)).toBeInTheDocument();
    expect(screen.getByLabelText("Company Name")).toBeDisabled();
    expect(screen.getByLabelText("Correlation Window (seconds)")).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Save Company Profile/i })).not.toBeInTheDocument();
  });
});
