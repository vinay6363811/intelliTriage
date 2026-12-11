import { useAuthStore } from "../stores/authStore";
import type { TokenResponse } from "../types/api";

export const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || "/api/v1").replace(/\/+$/, "");

export class ApiError extends Error {
  status: number;
  code: string;
  details: unknown;

  constructor(status: number, code: string, message: string, details?: unknown) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

let refreshInFlight: Promise<string | null> | null = null;

export async function refreshAccessToken(): Promise<string | null> {
  if (refreshInFlight) {
    return refreshInFlight;
  }
  refreshInFlight = (async () => {
    try {
      const res = await fetch(`${API_BASE_URL}/auth/refresh`, {
        method: "POST",
        credentials: "include",
      });
      if (!res.ok) {
        useAuthStore.getState().clearSession();
        return null;
      }
      const data = (await res.json()) as TokenResponse;
      useAuthStore
        .getState()
        .setSession(
          data.access_token,
          data.user,
          data.organization ?? data.user.organization ?? null,
        );
      return data.access_token;
    } catch {
      return null;
    } finally {
      refreshInFlight = null;
    }
  })();
  return refreshInFlight;
}

interface RequestOptions extends RequestInit {
  skipAuth?: boolean;
  retryOn401?: boolean;
}

export async function apiFetch<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { skipAuth = false, retryOn401 = true, headers, ...rest } = options;
  const url = path.startsWith("http") ? path : `${API_BASE_URL}${path}`;
  const reqHeaders = new Headers(headers);

  if (rest.body && !(rest.body instanceof FormData) && !reqHeaders.has("Content-Type")) {
    reqHeaders.set("Content-Type", "application/json");
  }

  const token = useAuthStore.getState().accessToken;
  if (!skipAuth && token) {
    reqHeaders.set("Authorization", `Bearer ${token}`);
  }

  const response = await fetch(url, {
    ...rest,
    headers: reqHeaders,
    credentials: "include",
  });

  if (response.status === 401 && !skipAuth && retryOn401) {
    const newToken = await refreshAccessToken();
    if (newToken) {
      reqHeaders.set("Authorization", `Bearer ${newToken}`);
      const retryRes = await fetch(url, {
        ...rest,
        headers: reqHeaders,
        credentials: "include",
      });
      return parseApiResponse<T>(retryRes);
    }
  }

  return parseApiResponse<T>(response);
}

async function parseApiResponse<T>(response: Response): Promise<T> {
  if (response.status === 204) {
    return undefined as T;
  }
  const contentType = response.headers.get("content-type") || "";
  const body = contentType.includes("application/json")
    ? await response.json()
    : await response.text();

  if (!response.ok) {
    if (typeof body === "object" && body !== null && "message" in body) {
      const errObj = body as { code?: string; message?: string; details?: unknown };
      throw new ApiError(
        response.status,
        errObj.code || "api_error",
        errObj.message || response.statusText,
        errObj.details,
      );
    }
    throw new ApiError(response.status, "http_error", response.statusText, body);
  }
  return body as T;
}
