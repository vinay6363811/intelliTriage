import { apiFetch } from "./client";
import type {
  Incident,
  IncidentDetail,
  IncidentSeverity,
  IncidentStatus,
  IncidentTimelineEntry,
  IngestSummaryResponse,
  PaginatedResponse,
  SimulateAlertRequest,
} from "../types/api";

export interface IncidentListParams {
  statuses?: IncidentStatus[];
  severities?: IncidentSeverity[];
  serviceId?: string;
  env?: string;
  q?: string;
  updatedAfter?: string;
  sortBy?: string;
  sortOrder?: "asc" | "desc";
  limit?: number;
  offset?: number;
}

export function fetchIncidents(
  params: IncidentListParams = {},
): Promise<PaginatedResponse<Incident>> {
  const qs = new URLSearchParams();
  if (params.statuses && params.statuses.length > 0) {
    qs.set("status", params.statuses.join(","));
  }
  if (params.severities && params.severities.length > 0) {
    qs.set("severity", params.severities.join(","));
  }
  if (params.serviceId) qs.set("service_id", params.serviceId);
  if (params.env) qs.set("env", params.env);
  if (params.q) qs.set("q", params.q);
  if (params.updatedAfter) qs.set("updated_after", params.updatedAfter);
  if (params.sortBy) qs.set("sort_by", params.sortBy);
  if (params.sortOrder) qs.set("sort_order", params.sortOrder);
  if (params.limit !== undefined) qs.set("limit", String(params.limit));
  if (params.offset !== undefined) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return apiFetch<PaginatedResponse<Incident>>(`/incidents${query ? `?${query}` : ""}`);
}

export function fetchIncidentDetail(incidentId: string): Promise<IncidentDetail> {
  return apiFetch<IncidentDetail>(`/incidents/${incidentId}`);
}

export function acknowledgeIncident(incidentId: string, note?: string): Promise<Incident> {
  return apiFetch<Incident>(`/incidents/${incidentId}/acknowledge`, {
    method: "POST",
    body: JSON.stringify({ note: note || null }),
  });
}

export function investigateIncident(incidentId: string, note?: string): Promise<Incident> {
  return apiFetch<Incident>(`/incidents/${incidentId}/investigate`, {
    method: "POST",
    body: JSON.stringify({ note: note || null }),
  });
}

export function resolveIncident(incidentId: string, resolution_note?: string): Promise<Incident> {
  return apiFetch<Incident>(`/incidents/${incidentId}/resolve`, {
    method: "POST",
    body: JSON.stringify({ resolution_note: resolution_note || null }),
  });
}

export function reopenIncident(incidentId: string): Promise<Incident> {
  return apiFetch<Incident>(`/incidents/${incidentId}/reopen`, { method: "POST" });
}

export function assignIncident(incidentId: string, assignedTo: string | null): Promise<Incident> {
  return apiFetch<Incident>(`/incidents/${incidentId}/assign`, {
    method: "POST",
    body: JSON.stringify({ assigned_to: assignedTo }),
  });
}

export function addIncidentComment(
  incidentId: string,
  comment: string,
): Promise<IncidentTimelineEntry> {
  return apiFetch<IncidentTimelineEntry>(`/incidents/${incidentId}/comments`, {
    method: "POST",
    body: JSON.stringify({ comment }),
  });
}

export function mergeIncidents(
  targetId: string,
  sourceIncidentIds: string[],
  reason?: string,
): Promise<Incident> {
  return apiFetch<Incident>(`/incidents/${targetId}/merge`, {
    method: "POST",
    body: JSON.stringify({ source_incident_ids: sourceIncidentIds, reason }),
  });
}

export function splitIncident(
  incidentId: string,
  alertIds: string[],
  newTitle?: string,
): Promise<Incident> {
  return apiFetch<Incident>(`/incidents/${incidentId}/split`, {
    method: "POST",
    body: JSON.stringify({ alert_ids: alertIds, new_title: newTitle || null }),
  });
}

export function simulatePrometheusAlert(
  payload: SimulateAlertRequest,
): Promise<IngestSummaryResponse> {
  return apiFetch<IngestSummaryResponse>("/webhooks/simulate", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
