import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { IntegrationsPage } from "../features/integrations/IntegrationsPage";
import { PrometheusIntegrationPanel } from "../features/integrations/PrometheusIntegrationPanel";
import { AlertSimulatorPage } from "../features/simulator/AlertSimulatorPage";
import { SafeExternalLink } from "../components/ui/Badges";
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

describe("Phase 9 Frontend Security Hardening", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    useAuthStore.getState().setSession("p9-jwt", {
      id: "user-admin-p9",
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

  it("keeps webhook ingestion API keys strictly in memory and never persists them in Web Storage", async () => {
    const getSessionSpy = vi.spyOn(Storage.prototype, "getItem");
    const setSessionSpy = vi.spyOn(Storage.prototype, "setItem");

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api-keys")) {
          return new Response(
            JSON.stringify({
              id: "key-p9-1",
              name: "Prometheus Integration",
              key_prefix: "itk_live_p9",
              scopes: ["ingest:alerts"],
              is_active: true,
              has_hmac: false,
              last_used_at: null,
              expires_at: null,
              created_at: new Date().toISOString(),
              plaintext_key: "itk_live_p9_supersecret",
              hmac_secret: null,
            }),
            { status: 201, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(JSON.stringify({}), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );

    renderWithProviders(
      <PrometheusIntegrationPanel
        isLoading={false}
        onSwitchToKeysTab={vi.fn()}
        statusData={{
          status: "ready",
          active_api_keys: 1,
          ingested_alerts: 0,
          last_received_at: null,
          webhook_endpoint: "/api/v1/alerts/webhook",
          metrics_endpoint: "/metrics",
          payload_mapping: [],
        }}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /^Generate Key$/i }));

    await waitFor(() => {
      expect(useAuthStore.getState().simulatorApiKey).toBe("itk_live_p9_supersecret");
    });

    expect(window.sessionStorage.length).toBe(0);
    expect(window.localStorage.length).toBe(0);
    expect(setSessionSpy).not.toHaveBeenCalled();
    expect(getSessionSpy).not.toHaveBeenCalled();

    // Verify simulator page also writes only to memory and clears cleanly on logout
    const { unmount } = renderWithProviders(<AlertSimulatorPage />);
    fireEvent.change(screen.getByLabelText("Webhook Bearer API Key"), {
      target: { value: "itk_live_typed_secret" },
    });
    expect(useAuthStore.getState().simulatorApiKey).toBe("itk_live_typed_secret");
    expect(setSessionSpy).not.toHaveBeenCalled();
    unmount();

    // Seed legacy key manually and confirm clearSession purges both memory and sessionStorage
    window.sessionStorage.setItem("intellitriage_simulator_api_key", "legacy-stale-key");
    useAuthStore.getState().clearSession();
    expect(useAuthStore.getState().accessToken).toBeNull();
    expect(useAuthStore.getState().simulatorApiKey).toBe("");
    expect(window.sessionStorage.getItem("intellitriage_simulator_api_key")).toBeNull();
  });

  it("masks listed API keys and neutralizes unsafe javascript:/data: links", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api-keys")) {
          return new Response(
            JSON.stringify([
              {
                id: "k-1",
                name: "Prod Alertmanager",
                key_prefix: "itk_live_abcd",
                scopes: ["ingest:alerts"],
                is_active: true,
                has_hmac: true,
                last_used_at: null,
                expires_at: null,
                created_at: new Date().toISOString(),
              },
            ]),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(
          JSON.stringify({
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
      }),
    );

    renderWithProviders(<IntegrationsPage />);
    fireEvent.click(screen.getByRole("button", { name: /^API Keys$/i }));
    expect(await screen.findByText(/itk_live_abcd\*\*\*/)).toBeInTheDocument();

    render(
      <div>
        <SafeExternalLink href="data:text/html,<script>alert(1)</script>" label="BlockedData" />
        <SafeExternalLink href="javascript:alert(1)" label="BlockedJs" />
        <SafeExternalLink href="https://runbooks.internal/ok" label="AllowedHttps" />
      </div>,
    );
    expect(screen.queryByText("BlockedData")).toBeNull();
    expect(screen.queryByText("BlockedJs")).toBeNull();
    expect(screen.getByRole("link", { name: /AllowedHttps/i })).toHaveAttribute(
      "rel",
      "noopener noreferrer",
    );
  });
});
