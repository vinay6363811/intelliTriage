import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { FoundationStatusPage } from "../features/foundation/FoundationStatusPage";
import { useAuthStore } from "../stores/authStore";

describe("FoundationStatusPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    useAuthStore.getState().clearSession();
  });

  it("displays IntelliTriage project name, backend status, database status, DB roundtrip & app health", async () => {
    useAuthStore.getState().setSession("test-admin-jwt", {
      id: "1",
      email: "admin@intellitriage.local",
      full_name: "Platform Admin",
      role: "admin",
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/health/live")) {
        return new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/health/db-test")) {
        return new Response(
          JSON.stringify({
            status: "ok",
            database: "connected",
            record_id: "rec-123",
            probe_key: "probe-abc",
            checked_at: "2026-12-10T10:00:00Z",
            total_records: 3,
            message: "Foundation PostgreSQL write and read verified",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/alerts/webhook")) {
        return new Response(
          JSON.stringify({
            success: true,
            received: 2,
            accepted_count: 2,
            persisted_count: 2,
            ingestion_id: "ing-test-uuid",
            created_incidents: 1,
            attached_alerts: 1,
            deduplicated_alerts: 3,
            outcomes: [
              {
                alert_id: "al-1",
                incident_id: "inc-1",
                dedup_key: "prometheus:abc",
                correlation_key: "default:prod:us-east-1:svc=checkout-api",
                source: "prometheus",
                outcome: "created",
              },
            ],
          }),
          {
            status: 201,
            headers: { "Content-Type": "application/json" },
          },
        );
      }
      return new Response(
        JSON.stringify({ status: "ok", database: "ok", event_bus: "connected" }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<FoundationStatusPage />);

    expect(screen.getByText("IntelliTriage")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByText("Connected (FastAPI)")).toBeInTheDocument();
      expect(screen.getByText("Connected (PostgreSQL)")).toBeInTheDocument();
      expect(screen.getByText("ok")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByText("Test Save & Retrieve"));
    await waitFor(() => {
      expect(screen.getByText("Foundation PostgreSQL write and read verified")).toBeInTheDocument();
      expect(screen.getByText(/probe-abc/)).toBeInTheDocument();
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "/health/db-test",
      expect.objectContaining({
        method: "POST",
        headers: { Authorization: "Bearer test-admin-jwt" },
      }),
    );

    fireEvent.click(screen.getByText("POST /api/v1/alerts/webhook"));
    await waitFor(() => {
      expect(screen.getByText("Status 201")).toBeInTheDocument();
      expect(screen.getByText("Accepted Alerts:")).toBeInTheDocument();
      expect(screen.getByText("Created Incidents:")).toBeInTheDocument();
      expect(screen.getByText("Attached to Incident:")).toBeInTheDocument();
      expect(screen.getByText("Deduplicated:")).toBeInTheDocument();
      expect(
        screen.getByText(/created\s*·\s*default:prod:us-east-1:svc=checkout-api/),
      ).toBeInTheDocument();
      expect(screen.getAllByText(/ing-test-uuid/).length).toBeGreaterThanOrEqual(1);
    });
  });

  it("displays real backend authentication errors cleanly in the webhook simulator", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/health/live")) {
        return new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/alerts/webhook")) {
        return new Response(
          JSON.stringify({
            code: "unauthorized",
            message: "Missing webhook API key",
            request_id: "req-401",
          }),
          { status: 401, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({ status: "ok", database: "ok", event_bus: "connected" }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<FoundationStatusPage />);
    fireEvent.click(screen.getByText("POST /api/v1/alerts/webhook"));
    await waitFor(() => {
      expect(screen.getByText("Status 401")).toBeInTheDocument();
      expect(screen.getByText("Authentication Error")).toBeInTheDocument();
      expect(screen.getByText("Missing webhook API key")).toBeInTheDocument();
    });
  });
});
