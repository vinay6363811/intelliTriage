import { apiFetch } from "./client";
import type {
  AnalyticsSummary,
  CorrelationDryRunResponse,
  CorrelationRule,
  EscalationPolicyItem,
  EscalationStepInput,
  IncidentSeverity,
  IntegrationCredential,
  IntegrationCredentialCreated,
  IntegrationDeliveryList,
  IntegrationsStatusResponse,
  PrometheusConnectionTestResult,
  PrometheusIntegrationOverview,
  PushSubscriptionItem,
  ServiceDependencyItem,
  ServiceItem,
  SilenceRule,
  SlackConfigResult,
  SlackConfigUpdatePayload,
  SlackDeliveriesResponse,
  SlackSimulationResponse,
  TeamItem,
  TeamMemberItem,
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

export async function fetchServices(): Promise<ServiceItem[]> {
  const raw = await apiFetch<unknown>("/services");
  return Array.isArray(raw) ? (raw as ServiceItem[]) : [];
}

export function createService(payload: {
  slug: string;
  name: string;
  description?: string;
  owner_team_id?: string | null;
  escalation_policy_id?: string | null;
  default_severity: IncidentSeverity;
}): Promise<ServiceItem> {
  return apiFetch<ServiceItem>("/services", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateService(
  serviceId: string,
  payload: {
    name?: string;
    description?: string | null;
    owner_team_id?: string | null;
    escalation_policy_id?: string | null;
    default_severity?: IncidentSeverity;
  },
): Promise<ServiceItem> {
  return apiFetch<ServiceItem>(`/services/${serviceId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteService(serviceId: string): Promise<void> {
  return apiFetch<void>(`/services/${serviceId}`, { method: "DELETE" });
}

export async function fetchTeams(): Promise<TeamItem[]> {
  const raw = await apiFetch<unknown>("/teams");
  return Array.isArray(raw) ? (raw as TeamItem[]) : [];
}

export function createTeam(payload: {
  name: string;
  slug: string;
  description?: string;
}): Promise<TeamItem> {
  return apiFetch<TeamItem>("/teams", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateTeam(
  teamId: string,
  payload: { name?: string; description?: string | null },
): Promise<TeamItem> {
  return apiFetch<TeamItem>(`/teams/${teamId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteTeam(teamId: string): Promise<void> {
  return apiFetch<void>(`/teams/${teamId}`, { method: "DELETE" });
}

export async function fetchTeamMembers(teamId: string): Promise<TeamMemberItem[]> {
  const raw = await apiFetch<unknown>(`/teams/${teamId}/members`);
  return Array.isArray(raw) ? (raw as TeamMemberItem[]) : [];
}

export function addTeamMember(
  teamId: string,
  payload: { user_id: string; team_role: "lead" | "member" },
): Promise<TeamMemberItem> {
  return apiFetch<TeamMemberItem>(`/teams/${teamId}/members`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function removeTeamMember(teamId: string, userId: string): Promise<void> {
  return apiFetch<void>(`/teams/${teamId}/members/${userId}`, { method: "DELETE" });
}

export async function fetchEscalationPolicies(): Promise<EscalationPolicyItem[]> {
  const raw = await apiFetch<unknown>("/escalation-policies");
  return Array.isArray(raw) ? (raw as EscalationPolicyItem[]) : [];
}

export function createEscalationPolicy(payload: {
  name: string;
  description?: string | null;
  steps: EscalationStepInput[];
}): Promise<EscalationPolicyItem> {
  return apiFetch<EscalationPolicyItem>("/escalation-policies", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateEscalationPolicy(
  policyId: string,
  payload: {
    name?: string;
    description?: string | null;
    steps?: EscalationStepInput[];
  },
): Promise<EscalationPolicyItem> {
  return apiFetch<EscalationPolicyItem>(`/escalation-policies/${policyId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteEscalationPolicy(policyId: string): Promise<void> {
  return apiFetch<void>(`/escalation-policies/${policyId}`, { method: "DELETE" });
}

export async function fetchServiceDependencies(): Promise<ServiceDependencyItem[]> {
  const raw = await apiFetch<unknown>("/services/dependencies");
  return Array.isArray(raw) ? (raw as ServiceDependencyItem[]) : [];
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

export function deleteServiceDependency(dependencyId: string): Promise<void> {
  return apiFetch<void>(`/services/dependencies/${dependencyId}`, { method: "DELETE" });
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

export async function fetchPrometheusIntegration(): Promise<PrometheusIntegrationOverview | null> {
  const raw = await apiFetch<unknown>("/integrations/prometheus");
  if (!raw || typeof raw !== "object" || Array.isArray(raw) || !("webhook_url" in raw)) {
    return null;
  }
  return raw as PrometheusIntegrationOverview;
}

export function updatePrometheusConfig(
  isEnabled: boolean,
): Promise<PrometheusIntegrationOverview> {
  return apiFetch<PrometheusIntegrationOverview>("/integrations/prometheus", {
    method: "PUT",
    body: JSON.stringify({ is_enabled: isEnabled }),
  });
}

export function createPrometheusCredential(payload: {
  name: string;
  enable_hmac?: boolean;
}): Promise<IntegrationCredentialCreated> {
  return apiFetch<IntegrationCredentialCreated>("/integrations/prometheus/credentials", {
    method: "POST",
    body: JSON.stringify({
      name: payload.name,
      scopes: ["ingest:alerts"],
      enable_hmac: Boolean(payload.enable_hmac),
    }),
  });
}

export function togglePrometheusCredential(
  keyId: string,
  isActive: boolean,
): Promise<IntegrationCredential> {
  return apiFetch<IntegrationCredential>(`/integrations/prometheus/credentials/${keyId}`, {
    method: "PATCH",
    body: JSON.stringify({ is_active: isActive }),
  });
}

export function rotatePrometheusCredential(
  keyId: string,
  payload?: { enable_hmac?: boolean | null; revoke_old_immediately?: boolean },
): Promise<IntegrationCredentialCreated> {
  return apiFetch<IntegrationCredentialCreated>(
    `/integrations/prometheus/credentials/${keyId}/rotate`,
    {
      method: "POST",
      body: JSON.stringify(payload ?? { revoke_old_immediately: true }),
    },
  );
}

export function revokePrometheusCredential(keyId: string): Promise<void> {
  return apiFetch<void>(`/integrations/prometheus/credentials/${keyId}`, {
    method: "DELETE",
  });
}

export async function fetchPrometheusDeliveries(
  limit = 25,
): Promise<IntegrationDeliveryList | null> {
  const raw = await apiFetch<unknown>(`/integrations/prometheus/deliveries?limit=${limit}`);
  if (!raw || typeof raw !== "object" || Array.isArray(raw) || !("items" in raw)) {
    return null;
  }
  return raw as IntegrationDeliveryList;
}

export function testPrometheusConnection(payload?: {
  mode?: "verify" | "probe";
  api_key_id?: string | null;
}): Promise<PrometheusConnectionTestResult> {
  return apiFetch<PrometheusConnectionTestResult>("/integrations/prometheus/test", {
    method: "POST",
    body: JSON.stringify(payload ?? { mode: "verify" }),
  });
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

export async function fetchPushDeliveries(
  limit = 20,
): Promise<Array<{
  id: string;
  incident_id: string | null;
  status: string;
  dedup_tag: string | null;
  attempt_count: number;
  error_message: string | null;
  sent_at: string;
}>> {
  const raw = await apiFetch<unknown>(`/push/deliveries?limit=${limit}`);
  return Array.isArray(raw) ? raw : [];
}
