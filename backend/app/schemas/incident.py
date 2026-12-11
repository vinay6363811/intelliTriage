"""Incident, timeline, merge/split, and action schemas."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.alert import AlertOut

IncidentStatus = Literal["triggered", "acknowledged", "investigating", "resolved", "suppressed"]
IncidentSeverity = Literal["P1", "P2", "P3", "P4"]


class IncidentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    incident_number: int
    title: str
    summary: str | None = None
    correlation_key: str
    status: IncidentStatus
    severity: IncidentSeverity
    priority_score: int
    service_id: uuid.UUID | None = None
    service_name: str | None = None
    service_slug: str | None = None
    environment: str | None = None
    affected_services: list[str] = Field(default_factory=list)
    assigned_to: uuid.UUID | None = None
    acknowledged_by: uuid.UUID | None = None
    resolved_by: uuid.UUID | None = None
    alert_count: int
    firing_alert_count: int
    first_triggered_at: datetime
    last_alert_at: datetime
    acknowledged_at: datetime | None = None
    resolved_at: datetime | None = None
    auto_resolve_enabled: bool
    escalation_step: int = 0
    next_escalation_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class IncidentTimelineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    incident_id: uuid.UUID
    actor_user_id: uuid.UUID | None = None
    actor_type: str
    action: str
    details: dict[str, Any]
    comment: str | None = None
    created_at: datetime


class IncidentAlertLinkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    alert_id: uuid.UUID
    correlation_reason: str
    correlation_score: int
    linked_at: datetime


class RootCauseHypothesisOut(BaseModel):
    title: str
    confidence: float
    category: str
    evidence: list[str]
    recommended_action: str


class IncidentDetailOut(IncidentOut):
    alerts: list[AlertOut] = Field(default_factory=list)
    timeline_entries: list[IncidentTimelineOut] = Field(default_factory=list)
    correlation_links: list[IncidentAlertLinkOut] = Field(default_factory=list)
    root_cause_hypotheses: list[RootCauseHypothesisOut] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict, validation_alias="metadata_json")


class IncidentInvestigateRequest(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class IncidentAcknowledgeRequest(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class IncidentResolveRequest(BaseModel):
    resolution_note: str | None = Field(default=None, max_length=2000)


class IncidentAssignRequest(BaseModel):
    assigned_to: uuid.UUID | None = None


class IncidentCommentRequest(BaseModel):
    comment: str = Field(min_length=1, max_length=4000)


class IncidentMergeRequest(BaseModel):
    source_incident_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)
    reason: str | None = Field(default=None, max_length=1000)


class IncidentSplitRequest(BaseModel):
    alert_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    new_title: str | None = Field(default=None, min_length=3, max_length=255)
