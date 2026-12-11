import { create } from "zustand";

import type { User } from "../types/api";

interface AuthState {
  accessToken: string | null;
  user: User | null;
  isBootstrapped: boolean;
  simulatorApiKey: string;
  setSession: (token: string, user: User) => void;
  setSimulatorApiKey: (key: string) => void;
  clearSession: () => void;
  markBootstrapped: () => void;
}

/** Keeps short-lived JWT access token & temporary webhook keys strictly in memory (never storage). */
export const useAuthStore = create<AuthState>((set) => ({
  accessToken: null,
  user: null,
  isBootstrapped: false,
  simulatorApiKey: "",
  setSession: (accessToken, user) =>
    set({ accessToken, user, isBootstrapped: true }),
  setSimulatorApiKey: (simulatorApiKey) => set({ simulatorApiKey }),
  clearSession: () => {
    if (typeof window !== "undefined") {
      try {
        window.sessionStorage.removeItem("intellitriage_simulator_api_key");
      } catch {
        // ignore storage errors
      }
    }
    set({ accessToken: null, user: null, simulatorApiKey: "", isBootstrapped: true });
  },
  markBootstrapped: () => set({ isBootstrapped: true }),
}));
