import { create } from "zustand";

import type { IncidentSeverity, IncidentStatus } from "../types/api";

export type WSConnectionStatus = "connected" | "connecting" | "reconnecting" | "disconnected";

export interface LiveToast {
  id: string;
  eventId?: string;
  title: string;
  message: string;
  severity: IncidentSeverity | "info";
  incidentId?: string;
}

interface UIState {
  wsStatus: WSConnectionStatus;
  wsReconnectAttempt: number;
  lastWsEventAt: string | null;
  manualReconnectNonce: number;
  isOffline: boolean;
  pwaUpdateAvailable: boolean;
  pwaOfflineReady: boolean;
  pwaUpdateHandler: (() => Promise<void>) | null;
  soundEnabled: boolean;
  statusFilter: IncidentStatus[];
  severityFilter: IncidentSeverity[];
  searchQuery: string;
  selectedIncidentId: string | null;
  toasts: LiveToast[];
  setWsStatus: (status: WSConnectionStatus, attempt?: number) => void;
  setLastWsEventAt: (iso: string) => void;
  triggerWsReconnect: () => void;
  setOffline: (offline: boolean) => void;
  setPwaUpdateAvailable: (available: boolean, handler?: (() => Promise<void>) | null) => void;
  setPwaOfflineReady: (ready: boolean) => void;
  applyPwaUpdate: () => Promise<void>;
  dismissPwaUpdate: () => void;
  toggleSound: () => void;
  setStatusFilter: (statuses: IncidentStatus[]) => void;
  setSeverityFilter: (severities: IncidentSeverity[]) => void;
  setSearchQuery: (q: string) => void;
  setSelectedIncidentId: (id: string | null) => void;
  pushToast: (toast: Omit<LiveToast, "id">) => void;
  dismissToast: (id: string) => void;
  resetTenantState: () => void;
}

export const useUIStore = create<UIState>((set) => ({
  wsStatus: "disconnected",
  wsReconnectAttempt: 0,
  lastWsEventAt: null,
  manualReconnectNonce: 0,
  isOffline: typeof navigator !== "undefined" ? !navigator.onLine : false,
  pwaUpdateAvailable: false,
  pwaOfflineReady: false,
  pwaUpdateHandler: null,
  soundEnabled: false,
  statusFilter: ["triggered", "acknowledged", "investigating"],
  severityFilter: [],
  searchQuery: "",
  selectedIncidentId: null,
  toasts: [],
  setWsStatus: (wsStatus, attempt = 0) =>
    set({ wsStatus, wsReconnectAttempt: attempt }),
  setLastWsEventAt: (lastWsEventAt) => set({ lastWsEventAt }),
  triggerWsReconnect: () =>
    set((s) => ({ manualReconnectNonce: s.manualReconnectNonce + 1 })),
  setOffline: (isOffline) => set({ isOffline }),
  setPwaUpdateAvailable: (pwaUpdateAvailable, handler = null) =>
    set({ pwaUpdateAvailable, pwaUpdateHandler: handler }),
  setPwaOfflineReady: (pwaOfflineReady) => set({ pwaOfflineReady }),
  applyPwaUpdate: async () => {
    let fn: (() => Promise<void>) | null = null;
    set((s) => {
      fn = s.pwaUpdateHandler;
      return { pwaUpdateAvailable: false };
    });
    if (fn) {
      await (fn as () => Promise<void>)();
    }
  },
  dismissPwaUpdate: () => set({ pwaUpdateAvailable: false }),
  toggleSound: () => set((s) => ({ soundEnabled: !s.soundEnabled })),
  setStatusFilter: (statusFilter) => set({ statusFilter }),
  setSeverityFilter: (severityFilter) => set({ severityFilter }),
  setSearchQuery: (searchQuery) => set({ searchQuery }),
  setSelectedIncidentId: (selectedIncidentId) => set({ selectedIncidentId }),
  pushToast: (toast) =>
    set((s) => {
      if (toast.eventId && s.toasts.some((t) => t.eventId === toast.eventId)) {
        return s;
      }
      return {
        toasts: [
          { ...toast, id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}` },
          ...s.toasts,
        ].slice(0, 4),
      };
    }),
  dismissToast: (id) =>
    set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
  resetTenantState: () =>
    set({
      wsStatus: "disconnected",
      wsReconnectAttempt: 0,
      lastWsEventAt: null,
      statusFilter: ["triggered", "acknowledged", "investigating"],
      severityFilter: [],
      searchQuery: "",
      selectedIncidentId: null,
      toasts: [],
    }),
}));
