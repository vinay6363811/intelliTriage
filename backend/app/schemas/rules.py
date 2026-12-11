"""Correlation rules, service catalog, and team schemas."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.alert import validate_safe_regex


def _validate_match_labels(value: dict[str, str] | None) -> dict[str, str] | None:
    if value is None:
        return None
    if len(value) > 25:
        raise ValueError("match_labels cannot contain more than 25 entries")
    cleaned: dict[str, str] = {}
    for k, v in value.items():
        key = k.strip()
        if not key or len(key) > 128:
            raise ValueError("match_labels keys must be 1..128 characters")
        if len(v) > 256:
            raise ValueError("match_labels values must be <= 256 characters")
        if v.startswith("regex:"):
            validate_safe_regex(v[len("regex:") :])
        cleaned[key] = v
    return cleaned


class CorrelationRuleCreate(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    priority: int = Field(default=100, ge=1, le=10000)
    is_enabled: bool = True
    match_labels: dict[str, str] = Field(default_factory=dict)
    group_by_keys: list[str] = Field(min_length=1, max_length=12)
    time_window_seconds: int = Field(default=1800, ge=30, le=86400)
    target_service_id: uuid.UUID | None = None
    severity_override: Literal["P1", "P2", "P3", "P4"] | None = None

    @field_validator("match_labels", mode="after")
    @classmethod
    def _check_match_labels(cls, value: dict[str, str]) -> dict[str, str]:
        return _validate_match_labels(value) or {}


class CorrelationRuleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    priority: int | None = Field(default=None, ge=1, le=10000)
    is_enabled: bool | None = None
    match_labels: dict[str, str] | None = None
    group_by_keys: list[str] | None = Field(default=None, min_length=1, max_length=12)
    time_window_seconds: int | None = Field(default=None, ge=30, le=86400)
    target_service_id: uuid.UUID | None = None
    severity_override: Literal["P1", "P2", "P3", "P4"] | None = None

    @field_validator("match_labels", mode="after")
    @classmethod
    def _check_match_labels(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        return _validate_match_labels(value)


class CorrelationRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None = None
    priority: int
    is_enabled: bool
    match_labels: dict[str, Any]
    group_by_keys: list[str]
    time_window_seconds: int
    target_service_id: uuid.UUID | None = None
    severity_override: str | None = None
    created_at: datetime
    updated_at: datetime


class CorrelationDryRunRequest(BaseModel):
    labels: dict[str, str] = Field(default_factory=dict)
    source: str = "prometheus"


class CorrelationDryRunResponse(BaseModel):
    dedup_key: str
    correlation_key: str
    matched_rule_id: uuid.UUID | None = None
    matched_rule_name: str | None = None
    time_window_seconds: int
    computed_severity: str
    existing_incident_id: uuid.UUID | None = None


class ServiceCreate(BaseModel):
    slug: str = Field(min_length=2, max_length=128, pattern=r"^[a-z0-9-]+$")
    name: str = Field(min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    owner_team_id: uuid.UUID | None = None
    default_severity: Literal["P1", "P2", "P3", "P4"] = "P3"


class ServiceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    name: str
    description: str | None = None
    owner_team_id: uuid.UUID | None = None
    escalation_policy_id: uuid.UUID | None = None
    default_severity: str
    created_at: datetime


class TeamCreate(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    slug: str = Field(min_length=2, max_length=128, pattern=r"^[a-z0-9-]+$")
    description: str | None = Field(default=None, max_length=2000)


class TeamOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    description: str | None = None
    created_at: datetime
