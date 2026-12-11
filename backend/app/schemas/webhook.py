"""Prometheus Alertmanager Webhook v4, Generic Alert JSON, and ingestion response schemas."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

_VALID_SEVERITIES = {
    "critical",
    "crit",
    "page",
    "p1",
    "high",
    "error",
    "p2",
    "warning",
    "warn",
    "p3",
    "info",
    "informational",
    "low",
    "p4",
}

_STATUS_ALIASES = {
    "firing": "firing",
    "triggered": "firing",
    "open": "firing",
    "resolved": "resolved",
    "ok": "resolved",
    "closed": "resolved",
}


def _normalize_utc_timestamp(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    normalized = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if normalized > datetime.now(UTC) + timedelta(hours=24):
        raise ValueError("Timestamp cannot be more than 24 hours in the future")
    return normalized


class AlertmanagerAlertPayload(BaseModel):
    """Individual alert object inside a Prometheus Alertmanager v4 webhook."""

    status: Literal["firing", "resolved"] = "firing"
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    startsAt: datetime | None = None
    endsAt: datetime | None = None
    generatorURL: str | None = None
    fingerprint: str | None = None

    @field_validator("startsAt", mode="after")
    @classmethod
    def _validate_starts_at(cls, v: datetime | None) -> datetime | None:
        return _normalize_utc_timestamp(v)

    @field_validator("endsAt", mode="after")
    @classmethod
    def _validate_ends_at(cls, v: datetime | None) -> datetime | None:
        # Real Prometheus Alertmanager uses Go's zero timestamp (0001-01-01T00:00:00Z)
        # on active firing alerts to mean "no end time yet".
        normalized = _normalize_utc_timestamp(v)
        if normalized is not None and normalized.year <= 1:
            return None
        return normalized

    @model_validator(mode="after")
    def _check_time_order(self) -> "AlertmanagerAlertPayload":
        if self.startsAt and self.endsAt and self.endsAt < self.startsAt:
            raise ValueError("endsAt must be greater than or equal to startsAt")
        return self


class AlertmanagerWebhookV4(BaseModel):
    """Standard Prometheus Alertmanager Webhook v4 payload."""

    version: str = "4"
    groupKey: str = ""
    truncatedAlerts: int = 0
    status: Literal["firing", "resolved"] = "firing"
    receiver: str = "intellitriage-webhook"
    groupLabels: dict[str, str] = Field(default_factory=dict)
    commonLabels: dict[str, str] = Field(default_factory=dict)
    commonAnnotations: dict[str, str] = Field(default_factory=dict)
    externalURL: str | None = None
    alerts: list[AlertmanagerAlertPayload] = Field(min_length=1, max_length=500)


class GenericAlertItem(BaseModel):
    """Normalized generic JSON alert payload accepted by POST /api/v1/alerts/webhook."""

    alert_name: str = Field(min_length=1, max_length=255)
    status: str = "firing"
    severity: str = "warning"
    source: str = Field(default="custom", pattern=r"^[a-z0-9][a-z0-9_-]{1,63}$")
    service: str | None = Field(default=None, max_length=128)
    env: str | None = Field(default=None, max_length=64)
    cluster: str | None = Field(default=None, max_length=64)
    instance: str | None = Field(default=None, max_length=128)
    summary: str | None = Field(default=None, max_length=512)
    description: str | None = Field(default=None, max_length=4000)
    runbook_url: str | None = None
    generator_url: str | None = None
    fingerprint: str | None = Field(default=None, max_length=128)
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    starts_at: datetime | None = None
    ends_at: datetime | None = None

    @field_validator("source", mode="before")
    @classmethod
    def _normalize_source_case(cls, v: Any) -> Any:
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("alert_name", mode="after")
    @classmethod
    def _strip_alert_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("alert_name must not be empty")
        return cleaned

    @field_validator("status", mode="after")
    @classmethod
    def _validate_status(cls, v: str) -> str:
        mapped = _STATUS_ALIASES.get(v.strip().lower())
        if mapped is None:
            raise ValueError(f"Unsupported status '{v}'; expected firing or resolved")
        return mapped

    @field_validator("severity", mode="after")
    @classmethod
    def _validate_severity(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if cleaned not in _VALID_SEVERITIES:
            raise ValueError(
                f"Unsupported severity '{v}'; expected critical, high, warning, or info"
            )
        return cleaned

    @field_validator("starts_at", "ends_at", mode="after")
    @classmethod
    def _validate_timestamps(cls, v: datetime | None) -> datetime | None:
        return _normalize_utc_timestamp(v)

    @model_validator(mode="after")
    def _check_time_order(self) -> "GenericAlertItem":
        if self.starts_at and self.ends_at and self.ends_at < self.starts_at:
            raise ValueError("ends_at must be greater than or equal to starts_at")
        return self


class GenericWebhookBatch(BaseModel):
    """Batch wrapper for generic JSON alerts."""

    source: str = Field(default="custom", pattern=r"^[a-z0-9][a-z0-9_-]{1,63}$")
    alerts: list[GenericAlertItem] = Field(min_length=1, max_length=500)

    @field_validator("source", mode="before")
    @classmethod
    def _normalize_batch_source_case(cls, v: Any) -> Any:
        return v.strip().lower() if isinstance(v, str) else v


class SimulateAlertRequest(BaseModel):
    """Operator-friendly payload to inject synthetic alerts from UI/CLI."""

    alert_name: str = Field(min_length=1, max_length=255)
    status: Literal["firing", "resolved"] = "firing"
    severity: Literal["critical", "high", "warning", "info"] = "critical"
    service: str = Field(default="checkout-api", max_length=128)
    env: str = Field(default="prod", max_length=64)
    cluster: str = Field(default="us-east-1", max_length=64)
    instance: str = Field(default="pod-checkout-7f9a", max_length=128)
    summary: str = Field(default="Simulated Prometheus alert", max_length=512)
    description: str = Field(default="Synthetic test event for verification", max_length=2000)
    runbook_url: str | None = None
    extra_labels: dict[str, str] = Field(default_factory=dict)
    repeat_count: int = Field(default=1, ge=1, le=20)


class IngestAlertOutcome(BaseModel):
    alert_id: uuid.UUID | None = None
    incident_id: uuid.UUID | None = None
    dedup_key: str
    correlation_key: str
    source: str = "prometheus"
    outcome: Literal["created", "attached", "deduplicated", "resolved", "suppressed", "noop"]


class IngestSummaryResponse(BaseModel):
    """Structured webhook ingestion response returned to Alertmanager and API callers."""

    success: bool = True
    received: int
    accepted_count: int = 0
    persisted_count: int = 0
    ingestion_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    received_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    source: str = "prometheus"
    idempotent_replay: bool = False
    created_incidents: int
    attached_alerts: int
    deduplicated_alerts: int
    resolved_alerts: int
    suppressed_alerts: int
    noop_alerts: int
    outcomes: list[IngestAlertOutcome]
    details: dict[str, Any] = Field(default_factory=dict)
