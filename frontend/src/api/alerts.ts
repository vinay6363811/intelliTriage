import { apiFetch } from "./client";
import type { Alert, AlertEvent, PaginatedResponse } from "../types/api";

export function fetchAlerts(params: {
  status?: string;
  severity?: string;
  source?: string;
  service?: string;
  env?: string;
  q?: string;
  label?: string;
  sortBy?: string;
  sortOrder?: "asc" | "desc";
  limit?: number;
  offset?: number;
} = {}): Promise<PaginatedResponse<Alert>> {
  const qs = new URLSearchParams();
  if (params.status) qs.set("status", params.status);
  if (params.severity) qs.set("severity", params.severity);
  if (params.source) qs.set("source", params.source);
  if (params.service) qs.set("service", params.service);
  if (params.env) qs.set("env", params.env);
  if (params.q) qs.set("q", params.q);
  if (params.label) qs.set("label", params.label);
  if (params.sortBy) qs.set("sort_by", params.sortBy);
  if (params.sortOrder) qs.set("sort_order", params.sortOrder);
  if (params.limit !== undefined) qs.set("limit", String(params.limit));
  if (params.offset !== undefined) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return apiFetch<PaginatedResponse<Alert>>(`/alerts${query ? `?${query}` : ""}`);
}

export function fetchAlertEvents(alertId: string): Promise<AlertEvent[]> {
  return apiFetch<AlertEvent[]>(`/alerts/${alertId}/events`);
}
