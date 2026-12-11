import { apiFetch } from "./client";
import type {
  AnalyticsSummary,
  CorrelationDryRunResponse,
  CorrelationRule,
  IncidentSeverity,
  IntegrationsStatusResponse,
  PushSubscriptionItem,
  ServiceDependencyItem,
  ServiceItem,
  SilenceRule,
  SlackConfigResult,
  SlackConfigUpdatePayload,
  SlackDeliveriesResponse,
  SlackSimulationResponse,
  TeamItem,
} from "../types/api";

export function fetchCorrelationRules(): Promise<CorrelationRule[]> {
  return apiFetch<CorrelationRule[]>("/correlation-rules");
}

export function createCorrelationRule(payload: {
  name: string;
  description?: string;
  priority: number;
  is_enabled: boolean;
  match_labels: Record<string, string>;
  group_by_keys: string[];
  time_window_seconds: number;
  severity_override?: IncidentSeverity | null;
}): Promise<CorrelationRule> {
  return apiFetch<CorrelationRule>("/correlation-rules", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function toggleCorrelationRule(
  ruleId: string,
  is_enabled: boolean,
): Promise<CorrelationRule> {
  return apiFetch<CorrelationRule>(`/correlation-rules/${ruleId}`, {
    method: "PATCH",
    body: JSON.stringify({ is_enabled }),
  });
}

export function deleteCorrelationRule(ruleId: string): Promise<void> {
  return apiFetch<void>(`/correlation-rules/${ruleId}`, { method: "DELETE" });
}

export function dryRunCorrelationRule(
  labels: Record<string, string>,
): Promise<CorrelationDryRunResponse> {
  return apiFetch<CorrelationDryRunResponse>("/correlation-rules/dry-run", {
    method: "POST",
    body: JSON.stringify({ labels, source: "prometheus" }),
  });
}

export function fetchServices(): Promise<ServiceItem[]> {
  return apiFetch<ServiceItem[]>("/services");
}

export function createService(payload: {
  slug: string;
  name: string;
  description?: string;
  default_severity: IncidentSeverity;
}): Promise<ServiceItem> {
  return apiFetch<ServiceItem>("/services", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchTeams(): Promise<TeamItem[]> {
  return apiFetch<TeamItem[]>("/teams");
}

export function fetchServiceDependencies(): Promise<ServiceDependencyItem[]> {
  return apiFetch<ServiceDependencyItem[]>("/services/dependencies");
}

export function createServiceDependency(payload: {
  service_id: string;
  depends_on_service_id: string;
  dependency_type: "hard" | "soft";
}): Promise<ServiceDependencyItem> {
  return apiFetch<ServiceDependencyItem>("/services/dependencies", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchSilences(includeExpired = false): Promise<SilenceRule[]> {
  return apiFetch<SilenceRule[]>(`/silences?include_expired=${includeExpired}`);
}

export function createSilence(payload: {
  name: string;
  matchers: Array<{ name: string; value: string; is_regex: boolean }>;
  starts_at: string;
  ends_at: string;
  reason: string;
}): Promise<SilenceRule> {
  return apiFetch<SilenceRule>("/silences", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function expireSilence(silenceId: string): Promise<SilenceRule> {
  return apiFetch<SilenceRule>(`/silences/${silenceId}`, { method: "DELETE" });
}

export function fetchAnalyticsSummary(windowHours = 24): Promise<AnalyticsSummary> {
  return apiFetch<AnalyticsSummary>(`/analytics/summary?window_hours=${windowHours}`);
}

export function fetchVapidPublicKey(): Promise<{ public_key: string; enabled: boolean }> {
  return apiFetch<{ public_key: string; enabled: boolean }>("/push/vapid-public-key");
}

export function fetchPushSubscriptions(): Promise<PushSubscriptionItem[]> {
  return apiFetch<PushSubscriptionItem[]>("/push/subscriptions");
}

export function registerPushSubscription(payload: {
  endpoint: string;
  keys: { p256dh: string; auth: string };
  platform: "android_pwa" | "desktop_pwa" | "web";
  min_severity?: IncidentSeverity;
  notify_on_resolved?: boolean;
}): Promise<PushSubscriptionItem> {
  return apiFetch<PushSubscriptionItem>("/push/subscriptions", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updatePushSubscriptionPreferences(
  subscriptionId: string,
  payload: {
    min_severity?: IncidentSeverity;
    notify_on_resolved?: boolean;
  },
): Promise<PushSubscriptionItem> {
  return apiFetch<PushSubscriptionItem>(`/push/subscriptions/${subscriptionId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deletePushSubscription(subscriptionId: string): Promise<void> {
  return apiFetch<void>(`/push/subscriptions/${subscriptionId}`, { method: "DELETE" });
}

export function sendTestPush(severity: IncidentSeverity = "P1"): Promise<{ sent: number }> {
  return apiFetch<{ sent: number }>("/push/test", {
    method: "POST",
    body: JSON.stringify({ severity }),
  });
}

export function fetchIntegrationsStatus(): Promise<IntegrationsStatusResponse> {
  return apiFetch<IntegrationsStatusResponse>("/integrations/status");
}

export function updateSlackConfig(
  payload: SlackConfigUpdatePayload,
): Promise<SlackConfigResult> {
  return apiFetch<SlackConfigResult>("/integrations/slack", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function disableSlackConfig(): Promise<{ status: string }> {
  return apiFetch<{ status: string }>("/integrations/slack", {
    method: "DELETE",
  });
}

export function testSlackIntegration(payload: {
  incident_id?: string | null;
  severity: IncidentSeverity;
  title: string;
  services: string[];
  alert_count: number;
}): Promise<SlackSimulationResponse> {
  return apiFetch<SlackSimulationResponse>("/integrations/slack/test", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function simulateSlackNotification(payload: {
  incident_id?: string | null;
  severity: IncidentSeverity;
  title: string;
  services: string[];
  alert_count: number;
}): Promise<SlackSimulationResponse> {
  return apiFetch<SlackSimulationResponse>("/integrations/slack/simulate", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchSlackDeliveries(): Promise<SlackDeliveriesResponse> {
  return apiFetch<SlackDeliveriesResponse>("/integrations/slack/deliveries");
}
