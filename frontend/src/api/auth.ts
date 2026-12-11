import { apiFetch } from "./client";
import type {
  ApiKeyCreated,
  ApiKeyItem,
  AuditLogItem,
  PaginatedResponse,
  TokenResponse,
  User,
  UserRole,
} from "../types/api";

export function loginRequest(email: string, password: string): Promise<TokenResponse> {
  return apiFetch<TokenResponse>("/auth/login", {
    method: "POST",
    skipAuth: true,
    body: JSON.stringify({ email, password, device_info: navigator.userAgent.slice(0, 200) }),
  });
}

export function logoutRequest(): Promise<void> {
  return apiFetch<void>("/auth/logout", { method: "POST" });
}

export function fetchMe(): Promise<User> {
  return apiFetch<User>("/auth/me");
}

export function createWsTicket(): Promise<{ ticket: string; expires_in: number }> {
  return apiFetch<{ ticket: string; expires_in: number }>("/auth/ws-ticket", {
    method: "POST",
  });
}

export function changeOwnPasswordRequest(payload: {
  current_password: string;
  new_password: string;
}): Promise<void> {
  return apiFetch<void>("/auth/change-password", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchUsers(): Promise<User[]> {
  return apiFetch<User[]>("/users");
}

export function createUser(payload: {
  email: string;
  full_name: string;
  password: string;
  role: UserRole;
}): Promise<User> {
  return apiFetch<User>("/users", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateUser(
  userId: string,
  payload: { role?: UserRole; is_active?: boolean; full_name?: string; password?: string },
): Promise<User> {
  return apiFetch<User>(`/users/${userId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function fetchApiKeys(): Promise<ApiKeyItem[]> {
  return apiFetch<ApiKeyItem[]>("/api-keys");
}

export function createApiKey(payload: {
  name: string;
  enable_hmac: boolean;
}): Promise<ApiKeyCreated> {
  return apiFetch<ApiKeyCreated>("/api-keys", {
    method: "POST",
    body: JSON.stringify({ ...payload, scopes: ["ingest:alerts"] }),
  });
}

export function revokeApiKey(keyId: string): Promise<void> {
  return apiFetch<void>(`/api-keys/${keyId}`, { method: "DELETE" });
}

export function fetchAuditLogs(limit = 30, offset = 0): Promise<PaginatedResponse<AuditLogItem>> {
  return apiFetch<PaginatedResponse<AuditLogItem>>(`/audit-logs?limit=${limit}&offset=${offset}`);
}
