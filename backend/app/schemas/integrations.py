"""Pydantic schemas for Phase E organization-scoped integration portal & delivery telemetry."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator


class PrometheusConfigUpdateRequest(BaseModel):
    is_enabled: bool


class CredentialToggleRequest(BaseModel):
    is_active: bool


class CredentialRotateRequest(BaseModel):
    enable_hmac: bool | None = None
    revoke_old_immediately: bool = True
    expires_at: datetime | None = None


class PrometheusConnectionTestRequest(BaseModel):
    mode: Literal["verify", "probe"] = "verify"
    api_key_id: uuid.UUID | None = None


class IntegrationCredentialOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    key_prefix: str
    masked_key: str
    scopes: list[str]
    is_active: bool
    has_hmac: bool = False
    rotated_from_id: uuid.UUID | None = None
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    created_at: datetime


class IntegrationCredentialCreatedOut(IntegrationCredentialOut):
    plaintext_key: str
    hmac_secret: str | None = None
    warning: str = "Save this credential now. Complete secrets are never shown again."


class IntegrationDeliveryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    provider: str
    api_key_id: uuid.UUID | None = None
    key_prefix: str | None = None
    endpoint: str
    http_status: int
    status: Literal["succeeded", "rejected", "failed"]
    source: str | None = None
    alert_count: int = 0
    created_incidents: int = 0
    deduplicated_alerts: int = 0
    error_code: str | None = None
    error_message: str | None = None
    client_ip: str | None = None
    is_test: bool = False
    idempotent_replay: bool = False
    created_at: datetime

    @field_validator("client_ip", mode="before")
    @classmethod
    def _coerce_ip(cls, value: Any) -> str | None:
        if value is None or isinstance(value, str):
            return value
        return str(value)


class IntegrationDeliveryListOut(BaseModel):
    total: int
    failed_count: int
    items: list[IntegrationDeliveryOut]


class PrometheusIntegrationOverviewOut(BaseModel):
    provider: Literal["prometheus"] = "prometheus"
    organization_id: uuid.UUID
    organization_name: str
    organization_slug: str
    is_enabled: bool
    status: Literal["connected", "ready", "disabled", "unconfigured"]
    webhook_url: str
    legacy_webhook_url: str
    metrics_endpoint: str
    active_credentials_count: int
    total_credentials_count: int
    ingested_alerts: int
    firing_alerts: int = 0
    total_alert_occurrences: int = 0
    duplicate_alerts_suppressed: int = 0
    open_incidents: int = 0
    last_delivery_at: datetime | None = None
    last_delivery_status: str | None = None
    last_error_at: datetime | None = None
    last_error_message: str | None = None
    credentials: list[IntegrationCredentialOut]
    payload_mapping: list[dict[str, str]]


class PrometheusCheckStepOut(BaseModel):
    name: str
    passed: bool
    detail: str


class PrometheusConnectionTestOut(BaseModel):
    ok: bool
    status: str
    webhook_url: str
    is_enabled: bool
    active_credentials_count: int
    checks: list[PrometheusCheckStepOut]
    sample_normalized_alert: dict[str, Any] | None = None
    delivery_id: uuid.UUID | None = None
    tested_at: datetime
