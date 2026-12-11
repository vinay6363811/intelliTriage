import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppShell } from "../components/layout/AppShell";
import { OverviewDashboardPage } from "../features/dashboard/OverviewDashboardPage";
import { useRealtimeEvents } from "../hooks/useRealtimeEvents";
import { useAuthStore } from "../stores/authStore";
import { useUIStore } from "../stores/uiStore";

class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  static OPEN = 1;
  static CLOSED = 3;

  readyState = FakeWebSocket.OPEN;
  url: string;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  sent: string[] = [];

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
    queueMicrotask(() => {
      this.onopen?.();
    });
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.();
  }

  emitServerJson(payload: unknown) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }
}

function RealtimeConsumer({ label }: { label: string }) {
  useRealtimeEvents();
  const wsStatus = useUIStore((s) => s.wsStatus);
  return <div data-testid={`status-${label}`}>{wsStatus}</div>;
}

describe("WebSocket Real-Time Updates, Deduplication & Reconnection", () => {
  beforeEach(() => {
    FakeWebSocket.instances = [];
    vi.stubGlobal("WebSocket", FakeWebSocket);
    useAuthStore.getState().setSession("jwt-token", {
      id: "u1",
      email: "sre@example.com",
      full_name: "OnCall SRE",
      role: "responder",
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
    });
  });

  afterEach(() => {
    useAuthStore.getState().clearSession();
    useUIStore.setState({ toasts: [], wsStatus: "disconnected", wsReconnectAttempt: 0 });
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("synchronizes two connected sessions and prevents duplicate UI events", async () => {
    let openIncidentCount = 1;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/auth/ws-ticket")) {
          return new Response(JSON.stringify({ ticket: `ticket-${Math.random()}`, expires_in: 30 }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.includes("/analytics/summary")) {
          return new Response(
            JSON.stringify({
              window_hours: 24,
              total_incidents: openIncidentCount,
              open_incidents: openIncidentCount,
              critical_incidents: openIncidentCount,
              high_incidents: 0,
              resolved_incidents: 0,
              mtta_seconds: null,
              mttr_seconds: null,
              total_alerts: openIncidentCount,
              unique_alerts: openIncidentCount,
              duplicate_alerts: 0,
              total_alert_events: openIncidentCount,
              deduplicated_events: 0,
              suppressed_events: 0,
              noise_reduction_ratio: 0,
              incidents_by_severity: [{ key: "P1", count: openIncidentCount }],
              top_noisy_alerts: [],
              service_health: [],
              alert_trends: [],
              recent_activity: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(
          JSON.stringify({ items: [], total: 0, limit: 20, offset: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    const pcClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const androidClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    render(
      <>
        <QueryClientProvider client={pcClient}>
          <MemoryRouter>
            <RealtimeConsumer label="pc" />
            <OverviewDashboardPage />
          </MemoryRouter>
        </QueryClientProvider>
        <QueryClientProvider client={androidClient}>
          <MemoryRouter>
            <RealtimeConsumer label="android" />
            <OverviewDashboardPage />
          </MemoryRouter>
        </QueryClientProvider>
      </>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("status-pc")).toHaveTextContent("connected");
      expect(screen.getByTestId("status-android")).toHaveTextContent("connected");
    });
    expect(FakeWebSocket.instances).toHaveLength(2);

    // Backend triggers new P1 incident -> broadcast to both PC and Android WebSockets
    openIncidentCount = 4;
    const sharedEvent = {
      event_id: "evt-unique-99",
      type: "incident.created",
      timestamp: new Date().toISOString(),
      payload: {
        incident_id: "inc-99",
        title: "Payment Gateway Down",
        severity: "P1",
      },
    };

    act(() => {
      for (const ws of FakeWebSocket.instances) {
        ws.emitServerJson(sharedEvent);
        // Duplicate delivery of the exact same event_id must be ignored
        ws.emitServerJson(sharedEvent);
      }
    });

    await waitFor(() => {
      const counts = screen.getAllByText("4");
      expect(counts.length).toBeGreaterThanOrEqual(2);
    });
    expect(useUIStore.getState().toasts).toHaveLength(1);
  });

  it("handles disconnect with automatic reconnect and catch-up sync", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/auth/ws-ticket")) {
        return new Response(JSON.stringify({ ticket: "ticket-abc", expires_in: 30 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ items: [], total: 0, limit: 20, offset: 0 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AppShell />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByText("Live WS")).toBeInTheDocument());
    expect(FakeWebSocket.instances).toHaveLength(1);

    // Simulate network drop -> reconnecting indicator
    act(() => {
      FakeWebSocket.instances[0].close();
    });
    expect(screen.getByText(/Reconnecting/)).toBeInTheDocument();

    // Advance backoff timer -> reconnects & calls updated_after catch-up sync
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });

    await waitFor(() => {
      expect(FakeWebSocket.instances).toHaveLength(2);
      expect(screen.getByText("Live WS")).toBeInTheDocument();
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("updated_after="),
        expect.anything(),
      );
    });
  });
});
