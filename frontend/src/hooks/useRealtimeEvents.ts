import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { createWsTicket } from "../api/auth";
import { fetchIncidents } from "../api/incidents";
import { useAuthStore } from "../stores/authStore";
import { useUIStore } from "../stores/uiStore";
import type { IncidentSeverity, WSEventEnvelope } from "../types/api";

const MAX_SEEN_EVENT_IDS = 500;
const PING_INTERVAL_MS = 20_000;
const STALE_WATCHDOG_INTERVAL_MS = 10_000;
const STALE_THRESHOLD_MS = 50_000;

function playAlertTone(severity: string): void {
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.value = severity === "P1" ? 880 : 660;
    gain.gain.setValueAtTime(0.06, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.25);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.25);
  } catch {
    // Ignore browser autoplay restrictions
  }
}

export function useRealtimeEvents(): void {
  const accessToken = useAuthStore((s) => s.accessToken);
  const organizationId = useAuthStore((s) => s.organization?.id ?? null);
  const manualReconnectNonce = useUIStore((s) => s.manualReconnectNonce);
  const setWsStatus = useUIStore((s) => s.setWsStatus);
  const setLastWsEventAt = useUIStore((s) => s.setLastWsEventAt);
  const pushToast = useUIStore((s) => s.pushToast);
  const queryClient = useQueryClient();

  const lastSyncRef = useRef<string>(new Date().toISOString());
  const seenEventIdsRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    if (!accessToken) {
      setWsStatus("disconnected", 0);
      return;
    }

    let cancelled = false;
    let isConnecting = false;
    let socket: WebSocket | null = null;
    let retryAttempt = 0;
    let reconnectTimer: number | null = null;
    let pingTimer: number | null = null;
    let staleTimer: number | null = null;
    let lastFrameAt = Date.now();

    const closeActiveSocket = () => {
      if (!socket) return;
      const active = socket;
      socket = null;
      active.onopen = null;
      active.onmessage = null;
      active.onclose = null;
      active.onerror = null;
      if (active.readyState === WebSocket.OPEN || active.readyState === WebSocket.CONNECTING) {
        active.close();
      }
    };

    const clearTimers = () => {
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      if (pingTimer !== null) {
        window.clearInterval(pingTimer);
        pingTimer = null;
      }
      if (staleTimer !== null) {
        window.clearInterval(staleTimer);
        staleTimer = null;
      }
    };

    const buildWsUrl = (ticket: string): string => {
      const encodedTicket = encodeURIComponent(ticket);
      const explicit = import.meta.env.VITE_WS_BASE_URL as string | undefined;
      if (explicit && explicit.trim().length > 0) {
        return `${explicit.trim().replace(/\/+$/, "")}/api/v1/ws/incidents?ticket=${encodedTicket}`;
      }
      const apiBase = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.trim();
      if (apiBase && /^https?:\/\//i.test(apiBase)) {
        try {
          const parsedApi = new URL(apiBase);
          const wsProto = parsedApi.protocol === "https:" ? "wss:" : "ws:";
          return `${wsProto}//${parsedApi.host}/api/v1/ws/incidents?ticket=${encodedTicket}`;
        } catch {
          // Fall back to current browser origin
        }
      }
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      return `${proto}//${window.location.host}/api/v1/ws/incidents?ticket=${encodedTicket}`;
    };

    const invalidateOperationalCaches = (
      incidentId?: string,
      alertId?: string,
      eventType?: string,
    ) => {
      const invalidateServices = () => {
        void queryClient.invalidateQueries({ queryKey: ["services"] });
      };

      if (eventType === "slack.delivery.updated") {
        void queryClient.invalidateQueries({ queryKey: ["integrations-status"] });
        void queryClient.invalidateQueries({ queryKey: ["slack-deliveries"] });
        return;
      }

      if (eventType === "service.health.updated") {
        invalidateServices();
        void queryClient.invalidateQueries({ queryKey: ["analytics"] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["incidents"] });
        void queryClient.invalidateQueries({ queryKey: ["alerts"] });
        void queryClient.invalidateQueries({ queryKey: ["analytics"] });
        void queryClient.invalidateQueries({ queryKey: ["integrations-status"] });
        invalidateServices();
      }

      if (incidentId) {
        void queryClient.invalidateQueries({ queryKey: ["incident", incidentId] });
      }
      if (alertId) {
        void queryClient.invalidateQueries({ queryKey: ["alert-events", alertId] });
      }
    };

    const scheduleReconnect = () => {
      if (cancelled || reconnectTimer !== null) return;
      retryAttempt += 1;
      setWsStatus("reconnecting", retryAttempt);
      const baseDelay = Math.min(30_000, 1_000 * 2 ** Math.min(5, retryAttempt - 1));
      const jitter = Math.floor(Math.random() * 500);
      reconnectTimer = window.setTimeout(() => {
        reconnectTimer = null;
        void connect();
      }, baseDelay + jitter);
    };

    const connect = async () => {
      if (cancelled || isConnecting) return;
      isConnecting = true;
      clearTimers();
      closeActiveSocket();
      setWsStatus(retryAttempt === 0 ? "connecting" : "reconnecting", retryAttempt);

      try {
        const { ticket } = await createWsTicket();
        if (cancelled) {
          isConnecting = false;
          return;
        }

        socket = new WebSocket(buildWsUrl(ticket));
        isConnecting = false;

        socket.onopen = async () => {
          const wasReconnect = retryAttempt > 0;
          retryAttempt = 0;
          lastFrameAt = Date.now();
          setWsStatus("connected", 0);

          pingTimer = window.setInterval(() => {
            if (socket && socket.readyState === WebSocket.OPEN) {
              socket.send("ping");
            }
          }, PING_INTERVAL_MS);

          staleTimer = window.setInterval(() => {
            if (socket && Date.now() - lastFrameAt > STALE_THRESHOLD_MS) {
              socket.close();
            }
          }, STALE_WATCHDOG_INTERVAL_MS);

          if (wasReconnect) {
            try {
              await fetchIncidents({ updatedAfter: lastSyncRef.current, limit: 100 });
            } catch {
              // Catch-up query failure still proceeds to invalidate caches
            }
            invalidateOperationalCaches();
          }
          lastSyncRef.current = new Date().toISOString();
        };

        socket.onmessage = (event) => {
          lastFrameAt = Date.now();
          if (event.data === "pong") {
            return;
          }
          try {
            const parsed: unknown = JSON.parse(event.data as string);
            if (
              !parsed ||
              typeof parsed !== "object" ||
              typeof (parsed as { type?: unknown }).type !== "string"
            ) {
              return;
            }
            const rawEnvelope = parsed as Partial<WSEventEnvelope>;
            const safePayload =
              rawEnvelope.payload && typeof rawEnvelope.payload === "object"
                ? (rawEnvelope.payload as Record<string, unknown>)
                : {};
            const envelope: WSEventEnvelope = {
              event_id: typeof rawEnvelope.event_id === "string" ? rawEnvelope.event_id : "",
              type: rawEnvelope.type as string,
              timestamp: typeof rawEnvelope.timestamp === "string" ? rawEnvelope.timestamp : "",
              payload: safePayload,
            };
            if (
              envelope.type === "system.heartbeat" ||
              envelope.type === "system.connected" ||
              envelope.type === "system.pong"
            ) {
              setLastWsEventAt(envelope.timestamp || new Date().toISOString());
              return;
            }

            // Defense-in-depth: drop any frame belonging to a different organization
            if (
              organizationId &&
              typeof envelope.payload.organization_id === "string" &&
              envelope.payload.organization_id !== organizationId
            ) {
              return;
            }

            // Duplicate UI event prevention via bounded event_id Set
            if (envelope.event_id) {
              const seen = seenEventIdsRef.current;
              if (seen.has(envelope.event_id)) {
                return;
              }
              seen.add(envelope.event_id);
              if (seen.size > MAX_SEEN_EVENT_IDS) {
                const oldest = seen.values().next().value;
                if (oldest) seen.delete(oldest);
              }
            }

            const ts = envelope.timestamp || new Date().toISOString();
            lastSyncRef.current = ts;
            setLastWsEventAt(ts);

            const incId =
              typeof envelope.payload.incident_id === "string"
                ? envelope.payload.incident_id
                : undefined;
            const alertId =
              typeof envelope.payload.alert_id === "string"
                ? envelope.payload.alert_id
                : undefined;
            invalidateOperationalCaches(incId, alertId, envelope.type);

            if (envelope.type === "incident.created" || envelope.type === "incident.escalated") {
              const sev = (envelope.payload.severity as IncidentSeverity) || "P2";
              const title =
                (envelope.payload.title as string) ||
                (envelope.type === "incident.escalated" ? "Incident Escalated" : "New Incident");
              pushToast({
                eventId: envelope.event_id,
                title: `[${sev}] ${envelope.type === "incident.escalated" ? "Escalated" : "Triggered"}`,
                message: title,
                severity: sev,
                incidentId: incId,
              });
              if (useUIStore.getState().soundEnabled) {
                playAlertTone(sev);
              }
              if (sev === "P1" && "vibrate" in navigator) {
                navigator.vibrate([200, 100, 200]);
              }
            }
          } catch {
            // Ignore malformed frame
          }
        };

        socket.onclose = () => {
          isConnecting = false;
          clearTimers();
          socket = null;
          if (!cancelled) {
            scheduleReconnect();
          }
        };

        socket.onerror = () => {
          isConnecting = false;
          socket?.close();
        };
      } catch {
        isConnecting = false;
        if (!cancelled) {
          scheduleReconnect();
        }
      }
    };

    const handleWakeOrOnline = () => {
      if (cancelled) return;
      if (document.visibilityState === "hidden") return;
      invalidateOperationalCaches();
      if (!socket || socket.readyState === WebSocket.CLOSED || socket.readyState === WebSocket.CLOSING) {
        clearTimers();
        retryAttempt = Math.max(1, retryAttempt);
        void connect();
      }
    };

    window.addEventListener("online", handleWakeOrOnline);
    document.addEventListener("visibilitychange", handleWakeOrOnline);

    seenEventIdsRef.current.clear();
    lastSyncRef.current = new Date().toISOString();
    void connect();

    return () => {
      cancelled = true;
      clearTimers();
      window.removeEventListener("online", handleWakeOrOnline);
      document.removeEventListener("visibilitychange", handleWakeOrOnline);
      closeActiveSocket();
      setWsStatus("disconnected", 0);
    };
  }, [
    accessToken,
    organizationId,
    manualReconnectNonce,
    queryClient,
    pushToast,
    setLastWsEventAt,
    setWsStatus,
  ]);
}
