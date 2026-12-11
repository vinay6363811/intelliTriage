import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useRealtimeEvents } from "../hooks/useRealtimeEvents";
import { useAuthStore } from "../stores/authStore";

class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readonly url: string;
  readyState = FakeWebSocket.OPEN;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send() {}
  close() {
    this.readyState = FakeWebSocket.CLOSED;
  }
}

function ProbeRealtime() {
  useRealtimeEvents();
  return null;
}

describe("Phase H Frontend Production Hosting Configuration", () => {
  beforeEach(() => {
    FakeWebSocket.instances = [];
    vi.stubGlobal("WebSocket", FakeWebSocket as unknown as typeof WebSocket);
    useAuthStore.getState().setSession("prod-jwt", {
      id: "u1",
      email: "admin@company.com",
      full_name: "Prod Admin",
      role: "admin",
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
    });
  });

  afterEach(() => {
    useAuthStore.getState().clearSession();
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("derives wss:// URL automatically from split HTTPS VITE_API_BASE_URL when VITE_WS_BASE_URL is omitted", async () => {
    vi.stubEnv("VITE_API_BASE_URL", "https://api.intellitriage.example/api/v1");
    vi.stubEnv("VITE_WS_BASE_URL", "");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(JSON.stringify({ ticket: "split-ticket-1", expires_in: 30 }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      ),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ProbeRealtime />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(FakeWebSocket.instances.length).toBe(1));
    expect(FakeWebSocket.instances[0].url).toBe(
      "wss://api.intellitriage.example/api/v1/ws/incidents?ticket=split-ticket-1",
    );
  });

  it("prefers explicit VITE_WS_BASE_URL when provided for separate WebSocket gateway", async () => {
    vi.stubEnv("VITE_API_BASE_URL", "https://api.intellitriage.example/api/v1");
    vi.stubEnv("VITE_WS_BASE_URL", "wss://ws.intellitriage.example/");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(JSON.stringify({ ticket: "explicit-ws-1", expires_in: 30 }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      ),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ProbeRealtime />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(FakeWebSocket.instances.length).toBe(1));
    expect(FakeWebSocket.instances[0].url).toBe(
      "wss://ws.intellitriage.example/api/v1/ws/incidents?ticket=explicit-ws-1",
    );
  });
});
