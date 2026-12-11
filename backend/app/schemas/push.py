"""Web Push subscriptions, analytics summaries, and audit log schemas."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.utils.urls import validate_push_endpoint


class PushSubscriptionKeys(BaseModel):
    p256dh: str = Field(min_length=8, max_length=512)
    auth: str = Field(min_length=8, max_length=512)


class PushSubscriptionCreate(BaseModel):
    endpoint: str = Field(min_length=10, max_length=1024)
    keys: PushSubscriptionKeys
    platform: Literal["android_pwa", "desktop_pwa", "web"] = "web"
    min_severity: Literal["P1", "P2", "P3", "P4"] = "P2"
    notify_on_resolved: bool = False

    @field_validator("endpoint")
    @classmethod
    def _validate_endpoint(cls, value: str) -> str:
        checked = validate_push_endpoint(value)
        if not checked:
            raise ValueError(
                "Push subscription endpoint must use HTTPS on a valid public push host"
            )
        return checked


class PushSubscriptionUpdate(BaseModel):
    min_severity: Literal["P1", "P2", "P3", "P4"] | None = None
    notify_on_resolved: bool | None = None


class PushSubscriptionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    platform: str
    endpoint: str
    min_severity: str = "P2"
    notify_on_resolved: bool = False
    is_active: bool
    last_seen_at: datetime
    created_at: datetime


class PushTestRequest(BaseModel):
    severity: Literal["P1", "P2", "P3", "P4"] = "P1"
    incident_id: uuid.UUID | None = None


class VapidPublicKeyOut(BaseModel):
    public_key: str
    enabled: bool


class AnalyticsBucket(BaseModel):
    key: str
    count: int


class ServiceHealthOut(BaseModel):
    service_id: uuid.UUID
    slug: str
    name: str
    default_severity: str
    open_incidents: int
    critical_incidents: int
    high_incidents: int
    warning_incidents: int = 0
    info_incidents: int = 0
    highest_severity: str | None = None
    environments: list[str] = Field(default_factory=list)
    firing_alerts: int
    health_status: Literal["healthy", "degraded", "critical"]


class AlertTrendPoint(BaseModel):
    bucket: str
    total_events: int
    unique_alerts: int
    duplicate_events: int


class IncidentTrendPoint(BaseModel):
    bucket: str
    triggered_incidents: int
    resolved_incidents: int


class RecentActivityOut(BaseModel):
    id: uuid.UUID
    incident_id: uuid.UUID
    incident_number: int
    incident_title: str
    severity: str
    action: str
    actor_type: str
    comment: str | None = None
    created_at: datetime


class RecurringIssueOut(BaseModel):
    correlation_key: str
    title: str
    service_slug: str | None = None
    incident_count: int
    open_count: int = 0
    total_alert_hits: int
    highest_severity: str
    last_seen_at: datetime


class SeverityTrendPoint(BaseModel):
    bucket: str
    p1: int
    p2: int
    p3: int
    p4: int


class RootCauseSummaryOut(BaseModel):
    category: str
    label: str
    incident_count: int
    percentage: float
    sample_title: str | None = None
    methodology: str = "rule_based_heuristic"


class AnalyticsSummaryOut(BaseModel):
    window_hours: int
    total_incidents: int
    open_incidents: int
    critical_incidents: int
    high_incidents: int
    warning_incidents: int = 0
    info_incidents: int = 0
    resolved_incidents: int
    mtta_seconds: float | None = None
    mttr_seconds: float | None = None
    total_alerts: int
    active_alerts: int = 0
    unique_alerts: int
    duplicate_alerts: int
    total_alert_events: int
    deduplicated_events: int
    suppressed_events: int
    noise_reduction_ratio: float
    incidents_by_severity: list[AnalyticsBucket]
    top_noisy_alerts: list[AnalyticsBucket]
    service_health: list[ServiceHealthOut] = Field(default_factory=list)
    alert_trends: list[AlertTrendPoint] = Field(default_factory=list)
    incident_trends: list[IncidentTrendPoint] = Field(default_factory=list)
    recent_activity: list[RecentActivityOut] = Field(default_factory=list)
    recurring_issues: list[RecurringIssueOut] = Field(default_factory=list)
    severity_trends: list[SeverityTrendPoint] = Field(default_factory=list)
    root_cause_summaries: list[RootCauseSummaryOut] = Field(default_factory=list)


class PushDeliveryLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    incident_id: uuid.UUID | None = None
    status: str
    dedup_tag: str | None = None
    attempt_count: int
    error_message: str | None = None
    sent_at: datetime


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor_user_id: uuid.UUID | None = None
    actor_ip: str | None = None
    action: str
    resource_type: str
    resource_id: str | None = None
    changes: dict[str, Any]
    created_at: datetime

    @field_validator("actor_ip", mode="before")
    @classmethod
    def _coerce_actor_ip(cls, value: Any) -> str | None:
        if value is None:
            return None
        return str(value)
