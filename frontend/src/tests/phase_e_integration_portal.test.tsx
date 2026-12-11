import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { IntegrationsPage } from "../features/integrations/IntegrationsPage";
import { useAuthStore } from "../stores/authStore";
import type { OrganizationRole, OrganizationSummary } from "../types/api";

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

function setOrgSession(myRole: OrganizationRole) {
  const org: OrganizationSummary = {
    id: "org-alpha-e",
    name: "Alpha Telemetry Inc",
    slug: "alpha-telemetry",
    status: "active",
    is_default: false,
    onboarding_completed: true,
    my_role: myRole,
  };
  useAuthStore.getState().setSession(
    "jwt-phase-e",
    {
      id: `user-${myRole}`,
      email: `${myRole}@alpha-e.io`,
      full_name: `Alpha ${myRole}`,
      role: myRole === "org_admin" ? "admin" : myRole === "engineer" ? "responder" : "viewer",
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
      organization: org,
    },
    org,
  );
}

function buildOverview(overrides?: { is_enabled?: boolean }) {
  const enabled = overrides?.is_enabled ?? true;
  return {
    provider: "prometheus",
    organization_id: "org-alpha-e",
    organization_name: "Alpha Telemetry Inc",
    organization_slug: "alpha-telemetry",
    is_enabled: enabled,
    status: enabled ? "connected" : "disabled",
    webhook_url: "https://intellitriage.example/api/v1/webhooks/prometheus/alpha-telemetry",
    legacy_webhook_url: "/api/v1/alerts/webhook",
    metrics_endpoint: "/metrics",
    active_credentials_count: 1,
    total_credentials_count: 1,
    ingested_alerts: 12,
    last_delivery_at: "2026-12-11T08:00:00Z",
    last_delivery_status: "succeeded",
    last_error_at: "2026-12-11T07:50:00Z",
    last_error_message: "Cross-tenant credential mismatch rejected",
    credentials: [
      {
        id: "cred-alpha-1",
        name: "Alpha Prod Cluster",
        key_prefix: "itk_live_a1",
        masked_key: "itk_live_a1***",
        scopes: ["ingest:alerts"],
        is_active: true,
        has_hmac: true,
        rotated_from_id: null,
        revoked_at: null,
        last_used_at: "2026-12-11T08:00:00Z",
        expires_at: null,
        created_at: "2026-12-11T07:00:00Z",
      },
    ],
    payload_mapping: [
      {
        prometheus_field: "labels.alertname",
        intellitriage_field: "alert_name",
        purpose: "Canonical alert identifier",
      },
    ],
  };
}

function mockPortalFetch(options?: { onAction?: (method: string, url: string, body: unknown) => void }) {
  let promEnabled = true;
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const parsedBody = init?.body && typeof init.body === "string" ? JSON.parse(init.body) : null;
    options?.onAction?.(method, url, parsedBody);

    if (url.endsWith("/integrations/status")) {
      return new Response(
        JSON.stringify({
          prometheus: {
            status: promEnabled ? "connected" : "disabled",
            is_enabled: promEnabled,
            organization_slug: "alpha-telemetry",
            active_api_keys: 1,
            ingested_alerts: 12,
            last_received_at: "2026-12-11T08:00:00Z",
            webhook_endpoint: "/api/v1/webhooks/prometheus/alpha-telemetry",
            metrics_endpoint: "/metrics",
            payload_mapping: buildOverview().payload_mapping,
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
      return new Response(JSON.stringify(buildOverview({ is_enabled: promEnabled })), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }

    if (url.endsWith("/integrations/prometheus") && method === "PUT") {
      promEnabled = Boolean((parsedBody as { is_enabled?: boolean })?.is_enabled);
      return new Response(JSON.stringify(buildOverview({ is_enabled: promEnabled })), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }

    if (url.includes("/integrations/prometheus/deliveries")) {
      return new Response(
        JSON.stringify({
          total: 1,
          failed_count: 1,
          items: [
            {
              id: "del-1",
              provider: "prometheus",
              api_key_id: "cred-alpha-1",
              key_prefix: "itk_live_a1",
              endpoint: "/api/v1/webhooks/prometheus/alpha-telemetry",
              http_status: 403,
              status: "rejected",
              source: "prometheus",
              alert_count: 0,
              created_incidents: 0,
              deduplicated_alerts: 0,
              error_code: "cross_tenant_credential_mismatch",
              error_message: "Cross-tenant credential mismatch rejected",
              client_ip: "127.0.0.1",
              is_test: false,
              created_at: "2026-12-11T07:50:00Z",
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (url.endsWith("/integrations/prometheus/credentials") && method === "POST") {
      return new Response(
        JSON.stringify({
          id: "cred-alpha-new",
          name: "New Cluster Key",
          key_prefix: "itk_live_new",
          masked_key: "itk_live_new***",
          scopes: ["ingest:alerts"],
          is_active: true,
          has_hmac: true,
          rotated_from_id: null,
          revoked_at: null,
          last_used_at: null,
          expires_at: null,
          created_at: "2026-12-11T08:05:00Z",
          plaintext_key: "itk_live_new_copy_once_secret",
          hmac_secret: "hmac_copy_once_secret",
          warning: "Save this credential now.",
        }),
        { status: 201, headers: { "Content-Type": "application/json" } },
      );
    }

    if (url.endsWith("/rotate") && method === "POST") {
      return new Response(
        JSON.stringify({
          id: "cred-alpha-rot",
          name: "Alpha Prod Cluster (Rotated)",
          key_prefix: "itk_live_rot",
          masked_key: "itk_live_rot***",
          scopes: ["ingest:alerts"],
          is_active: true,
          has_hmac: true,
          rotated_from_id: "cred-alpha-1",
          revoked_at: null,
          last_used_at: null,
          expires_at: null,
          created_at: "2026-12-11T08:10:00Z",
          plaintext_key: "itk_live_rot_copy_once_secret",
          hmac_secret: "hmac_rot_secret",
          warning: "Save rotated credential.",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (url.endsWith("/integrations/prometheus/test") && method === "POST") {
      return new Response(
        JSON.stringify({
          ok: true,
          status: "connected",
          webhook_url: "https://intellitriage.example/api/v1/webhooks/prometheus/alpha-telemetry",
          is_enabled: true,
          active_credentials_count: 1,
          checks: [
            { name: "Integration Enabled", passed: true, detail: "Prometheus ingestion active." },
            { name: "Active Credential Present", passed: true, detail: "1 active credential." },
          ],
          sample_normalized_alert: { alert_name: "HighCPU" },
          delivery_id: "del-test-1",
          tested_at: "2026-12-11T08:12:00Z",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (url.includes("/integrations/prometheus/credentials/") && method === "PATCH") {
      return new Response(JSON.stringify(buildOverview().credentials[0]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }

    if (url.includes("/integrations/prometheus/credentials/") && method === "DELETE") {
      return new Response(null, { status: 204 });
    }

    return new Response(JSON.stringify([]), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
}

describe("Phase E Organization-Scoped Integration Portal", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  afterEach(() => {
    useAuthStore.getState().clearSession();
    vi.unstubAllGlobals();
  });

  it("renders org-scoped webhook URL, credentials lifecycle, copy-once banner, telemetry, and verification for org_admin", async () => {
    setOrgSession("org_admin");
    const calls: Array<{ method: string; url: string; body: unknown }> = [];
    vi.stubGlobal(
      "fetch",
      mockPortalFetch({ onAction: (method, url, body) => calls.push({ method, url, body }) }),
    );

    renderWithProviders(<IntegrationsPage />);

    expect(
      await screen.findByTestId("prometheus-last-error"),
    ).toHaveTextContent("Cross-tenant credential mismatch rejected");
    expect(screen.getByTestId("prometheus-org-webhook-url")).toHaveTextContent(
      "/api/v1/webhooks/prometheus/alpha-telemetry",
    );
    expect(screen.getByTestId("prometheus-alertmanager-yaml")).toHaveTextContent(
      "/api/v1/webhooks/prometheus/alpha-telemetry",
    );
    expect(screen.getByText("itk_live_a1***")).toBeInTheDocument();

    // Generate Key & confirm copy-once display
    fireEvent.click(screen.getByTestId("generate-prom-credential-btn"));
    expect(await screen.findByTestId("copy-once-credential-banner")).toBeInTheDocument();
    expect(screen.getByTestId("copy-once-plaintext-key")).toHaveTextContent(
      "itk_live_new_copy_once_secret",
    );
    fireEvent.click(screen.getByRole("button", { name: /^Dismiss$/i }));
    expect(screen.queryByTestId("copy-once-credential-banner")).toBeNull();

    // Rotate existing credential
    fireEvent.click(screen.getByRole("button", { name: /^Rotate$/i }));
    expect(await screen.findByTestId("copy-once-plaintext-key")).toHaveTextContent(
      "itk_live_rot_copy_once_secret",
    );

    // Toggle integration disable + confirm revoke
    fireEvent.click(screen.getByTestId("prometheus-enable-toggle"));
    fireEvent.click(screen.getByRole("button", { name: /^Revoke$/i }));
    fireEvent.click(screen.getByRole("button", { name: /^Confirm Revoke$/i }));

    // Safe verification check
    fireEvent.click(screen.getByRole("button", { name: /^Verify Connection$/i }));
    expect(await screen.findByTestId("prometheus-verify-result")).toHaveTextContent(
      "Prometheus Integration Verified Ready",
    );

    await waitFor(() => {
      expect(calls.some((c) => c.method === "PUT" && c.url.endsWith("/integrations/prometheus"))).toBe(
        true,
      );
      expect(
        calls.some(
          (c) =>
            c.method === "DELETE" &&
            c.url.endsWith("/integrations/prometheus/credentials/cred-alpha-1"),
        ),
      ).toBe(true);
    });
  });

  it("enforces engineer and viewer RBAC controls cleanly in the portal UI", async () => {
    setOrgSession("engineer");
    vi.stubGlobal("fetch", mockPortalFetch());
    const { unmount } = renderWithProviders(<IntegrationsPage />);

    expect(await screen.findByText("itk_live_a1***")).toBeInTheDocument();
    expect(screen.getByTestId("prometheus-org-webhook-url")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Verify Connection$/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Test Prometheus Webhook/i })).toBeInTheDocument();
    expect(screen.queryByTestId("generate-prom-credential-btn")).toBeNull();
    expect(screen.queryByTestId("prometheus-enable-toggle")).toBeNull();
    expect(screen.queryByRole("button", { name: /^Rotate$/i })).toBeNull();
    unmount();

    setOrgSession("viewer");
    renderWithProviders(<IntegrationsPage />);
    expect(await screen.findByText("itk_live_a1***")).toBeInTheDocument();
    expect(screen.getByTestId("prometheus-org-webhook-url")).toBeInTheDocument();
    expect(screen.getByText(/Viewers cannot dispatch live webhook probes/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Verify Connection$/i })).toBeNull();
    expect(screen.queryByTestId("generate-prom-credential-btn")).toBeNull();
    expect(screen.queryByTestId("prometheus-enable-toggle")).toBeNull();
  });
});
