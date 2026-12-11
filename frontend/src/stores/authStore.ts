import { create } from "zustand";

import type { OrganizationSummary, User } from "../types/api";

export function isOrgAdminUser(
  user: User | null | undefined,
  organization?: OrganizationSummary | null,
): boolean {
  const orgRole = organization?.my_role ?? user?.organization?.my_role;
  if (orgRole) {
    return orgRole === "org_admin";
  }
  return user?.role === "admin";
}

export function canOperateIntegrations(
  user: User | null | undefined,
  organization?: OrganizationSummary | null,
): boolean {
  const orgRole = organization?.my_role ?? user?.organization?.my_role;
  if (orgRole) {
    return orgRole === "org_admin" || orgRole === "engineer";
  }
  return user?.role === "admin" || user?.role === "responder";
}

interface AuthState {
  accessToken: string | null;
  user: User | null;
  organization: OrganizationSummary | null;
  isBootstrapped: boolean;
  simulatorApiKey: string;
  setSession: (token: string, user: User, organization?: OrganizationSummary | null) => void;
  setOrganization: (organization: OrganizationSummary | null) => void;
  setSimulatorApiKey: (key: string) => void;
  clearSession: () => void;
  markBootstrapped: () => void;
}

/** Keeps short-lived JWT access token & temporary webhook keys strictly in memory (never storage). */
export const useAuthStore = create<AuthState>((set) => ({
  accessToken: null,
  user: null,
  organization: null,
  isBootstrapped: false,
  simulatorApiKey: "",
  setSession: (accessToken, user, organization = null) =>
    set({
      accessToken,
      user,
      organization: organization ?? user.organization ?? null,
      isBootstrapped: true,
    }),
  setOrganization: (organization) =>
    set((state) => ({
      organization,
      user: state.user ? { ...state.user, organization } : state.user,
    })),
  setSimulatorApiKey: (simulatorApiKey) => set({ simulatorApiKey }),
  clearSession: () => {
    if (typeof window !== "undefined") {
      try {
        window.sessionStorage.removeItem("intellitriage_simulator_api_key");
      } catch {
        // ignore storage errors
      }
    }
    set({
      accessToken: null,
      user: null,
      organization: null,
      simulatorApiKey: "",
      isBootstrapped: true,
    });
  },
  markBootstrapped: () => set({ isBootstrapped: true }),
}));
