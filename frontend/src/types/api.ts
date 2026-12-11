export type UserRole = "admin" | "responder" | "viewer";
export type IncidentStatus = "triggered" | "acknowledged" | "investigating" | "resolved" | "suppressed";
export type IncidentSeverity = "P1" | "P2" | "P3" | "P4";
export type AlertStatus = "firing" | "resolved" | "suppressed" | "expired";
export type AlertSeverity = "critical" | "high" | "warning" | "info";

export interface User {
  id: string;
  email: string;
  full_name: string;
  role: UserRole;
  is_active: boolean;
  timezone: string;
  last_login_at: string | null;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: User;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface Alert {
  id: string;
  incident_id: string | null;
  fingerprint: string;
  dedup_key: string;
  alert_name: string;
  status: AlertStatus;
  severity: AlertSeverity;
  source: string;
  labels: Record<string, string>;
  annotations: Record<string, string>;
  generator_url: string | null;
  starts_at: string;
  ends_at: string | null;
  occurrence_count: number;
  duplicate_count: number;
  is_flapping: boolean;
  first_seen_at: string;
  last_seen_at: string;
}

export interface AlertEvent {
  id: string;
  alert_id: string | null;
  incident_id: string | null;
  event_type: string;
  payload: Record<string, unknown>;
  received_at: string;
}

export interface IncidentTimelineEntry {
  id: string;
  incident_id: string;
  actor_user_id: string | null;
  actor_type: string;
  action: string;
  details: Record<string, unknown>;
  comment: string | null;
  created_at: string;
}

export interface IncidentAlertLink {
  alert_id: string;
  correlation_reason: string;
  correlation_score: number;
  linked_at: string;
}

export interface RootCauseHypothesis {
  title: string;
  confidence: number;
  category: string;
  evidence: string[];
  recommended_action: string;
}

export interface Incident {
  id: string;
  incident_number: number;
  title: string;
  summary: string | null;
  correlation_key: string;
  status: IncidentStatus;
  severity: IncidentSeverity;
  priority_score: number;
  service_id: string | null;
  service_name?: string | null;
  service_slug?: string | null;
  environment?: string | null;
  affected_services?: string[];
  assigned_to: string | null;
  acknowledged_by: string | null;
  resolved_by: string | null;
  alert_count: number;
  firing_alert_count: number;
  first_triggered_at: string;
  last_alert_at: string;
  acknowledged_at: string | null;
  resolved_at: string | null;
  auto_resolve_enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface IncidentDetail extends Incident {
  alerts: Alert[];
  timeline_entries: IncidentTimelineEntry[];
  correlation_links: IncidentAlertLink[];
  root_cause_hypotheses: RootCauseHypothesis[];
  metadata: Record<string, unknown>;
}

export interface CorrelationRule {
  id: string;
  name: string;
  description: string | null;
  priority: number;
  is_enabled: boolean;
  match_labels: Record<string, string>;
  group_by_keys: string[];
  time_window_seconds: number;
  target_service_id: string | null;
  severity_override: IncidentSeverity | null;
  created_at: string;
  updated_at: string;
}

export interface CorrelationDryRunResponse {
  dedup_key: string;
  correlation_key: string;
  matched_rule_id: string | null;
  matched_rule_name: string | null;
  time_window_seconds: number;
  computed_severity: IncidentSeverity;
  existing_incident_id: string | null;
}

export interface ServiceItem {
  id: string;
  slug: string;
  name: string;
  description: string | null;
  owner_team_id: string | null;
  escalation_policy_id: string | null;
  default_severity: IncidentSeverity;
  created_at: string;
}

export interface ServiceDependencyItem {
  id: string;
  service_id: string;
  depends_on_service_id: string;
  dependency_type: string;
}

export interface TeamItem {
  id: string;
  name: string;
  slug: string;
  description: string | null;
  created_at: string;
}

export interface SilenceRule {
  id: string;
  name: string;
  matchers: Array<{ name: string; value: string; is_regex: boolean }>;
  starts_at: string;
  ends_at: string;
  reason: string;
  created_by: string | null;
  is_active: boolean;
  created_at: string;
}

export interface PushSubscriptionItem {
  id: string;
  platform: string;
  endpoint: string;
  min_severity: IncidentSeverity;
  notify_on_resolved: boolean;
  is_active: boolean;
  last_seen_at: string;
  created_at: string;
}

export interface ServiceHealthItem {
  service_id: string;
  slug: string;
  name: string;
  default_severity: IncidentSeverity;
  open_incidents: number;
  critical_incidents: number;
  high_incidents: number;
  warning_incidents?: number;
  info_incidents?: number;
  highest_severity?: IncidentSeverity | null;
  environments?: string[];
  firing_alerts: number;
  health_status: "healthy" | "degraded" | "critical";
}

export interface AlertTrendPoint {
  bucket: string;
  total_events: number;
  unique_alerts: number;
  duplicate_events: number;
}

export interface IncidentTrendPoint {
  bucket: string;
  triggered_incidents: number;
  resolved_incidents: number;
}

export interface RecentActivityItem {
  id: string;
  incident_id: string;
  incident_number: number;
  incident_title: string;
  severity: IncidentSeverity;
  action: string;
  actor_type: string;
  comment: string | null;
  created_at: string;
}

export interface AnalyticsSummary {
  window_hours: number;
  total_incidents: number;
  open_incidents: number;
  critical_incidents: number;
  high_incidents: number;
  warning_incidents?: number;
  info_incidents?: number;
  resolved_incidents: number;
  mtta_seconds: number | null;
  mttr_seconds: number | null;
  total_alerts: number;
  active_alerts?: number;
  unique_alerts: number;
  duplicate_alerts: number;
  total_alert_events: number;
  deduplicated_events: number;
  suppressed_events: number;
  noise_reduction_ratio: number;
  incidents_by_severity: Array<{ key: string; count: number }>;
  top_noisy_alerts: Array<{ key: string; count: number }>;
  service_health: ServiceHealthItem[];
  alert_trends: AlertTrendPoint[];
  incident_trends?: IncidentTrendPoint[];
  recent_activity: RecentActivityItem[];
}

export interface AuditLogItem {
  id: string;
  actor_user_id: string | null;
  actor_ip: string | null;
  action: string;
  resource_type: string;
  resource_id: string | null;
  changes: Record<string, unknown>;
  created_at: string;
}

export interface ApiKeyItem {
  id: string;
  name: string;
  key_prefix: string;
  scopes: string[];
  is_active: boolean;
  has_hmac: boolean;
  last_used_at: string | null;
  expires_at: string | null;
  created_at: string;
}

export interface ApiKeyCreated extends ApiKeyItem {
  plaintext_key: string;
  hmac_secret: string | null;
}

export interface SimulateAlertRequest {
  alert_name: string;
  status: "firing" | "resolved";
  severity: AlertSeverity;
  service: string;
  env: string;
  cluster: string;
  instance: string;
  summary: string;
  description: string;
  runbook_url?: string;
  repeat_count: number;
}

export interface IngestAlertOutcome {
  alert_id?: string | null;
  incident_id?: string | null;
  dedup_key: string;
  correlation_key: string;
  source: string;
  outcome: string;
}

export interface IngestSummaryResponse {
  received: number;
  source?: string;
  idempotent_replay?: boolean;
  created_incidents: number;
  attached_alerts: number;
  deduplicated_alerts: number;
  resolved_alerts: number;
  suppressed_alerts: number;
  noop_alerts: number;
  outcomes?: IngestAlertOutcome[];
}

export interface WSEventEnvelope {
  event_id?: string;
  type: string;
  timestamp: string;
  payload: Record<string, unknown>;
}

export interface PrometheusMappingEntry {
  prometheus_field: string;
  intellitriage_field: string;
  purpose: string;
}

export interface PrometheusStatus {
  status: "connected" | "ready" | "unconfigured";
  active_api_keys: number;
  ingested_alerts: number;
  last_received_at: string | null;
  webhook_endpoint: string;
  metrics_endpoint: string;
  payload_mapping: PrometheusMappingEntry[];
}

export interface SlackEventPreferences {
  created: boolean;
  escalated: boolean;
  acknowledged: boolean;
  resolved: boolean;
}

export interface SlackStatus {
  configured: boolean;
  source: "database" | "environment" | "none";
  is_enabled: boolean;
  masked_webhook_url?: string | null;
  channel_name: string;
  min_severity: IncidentSeverity;
  event_preferences?: SlackEventPreferences;
  total_sent: number;
  last_sent_at: string | null;
}

export interface IntegrationsStatusResponse {
  prometheus: PrometheusStatus;
  slack: SlackStatus;
}

export interface SlackConfigUpdatePayload {
  webhook_url?: string | null;
  channel_name: string;
  min_severity: IncidentSeverity;
  is_enabled: boolean;
  event_preferences?: SlackEventPreferences;
}

export interface SlackConfigResult {
  configured: boolean;
  source: "database" | "environment" | "none";
  is_enabled: boolean;
  masked_webhook_url?: string | null;
  channel_name: string;
  min_severity: IncidentSeverity;
  event_preferences?: SlackEventPreferences;
}

export interface SlackDeliveryLogItem {
  id: string;
  incident_id: string | null;
  status: string;
  dedup_tag: string | null;
  attempt_count: number;
  error_message: string | null;
  sent_at: string;
}

export interface SlackDeliveriesResponse {
  total_failed: number;
  items: SlackDeliveryLogItem[];
}

export interface SlackDispatchMetadata {
  incident_id: string;
  incident_number: number;
  severity: IncidentSeverity;
  event_type?: string;
  affected_services: string[];
  alert_count: number;
  dashboard_link: string;
}

export interface SlackDispatchPayload {
  text: string;
  blocks: Array<Record<string, unknown>>;
  channel?: string;
  metadata: SlackDispatchMetadata;
}

export interface SlackSimulationResponse {
  delivered: boolean;
  mode:
    | "live"
    | "simulated"
    | "failed"
    | "deduplicated"
    | "skipped_severity"
    | "skipped_preference";
  status_code?: number;
  attempts?: number;
  reason?: string;
  payload: SlackDispatchPayload | null;
}
