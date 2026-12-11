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
    escalation_policy_id: uuid.UUID | None = None
    default_severity: Literal["P1", "P2", "P3", "P4"] = "P3"


class ServiceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    owner_team_id: uuid.UUID | None = None
    escalation_policy_id: uuid.UUID | None = None
    default_severity: Literal["P1", "P2", "P3", "P4"] | None = None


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


class TeamUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=2000)


class TeamOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    description: str | None = None
    created_at: datetime


class TeamMemberAddRequest(BaseModel):
    user_id: uuid.UUID
    team_role: Literal["lead", "member"] = "member"


class TeamMemberOut(BaseModel):
    team_id: uuid.UUID
    user_id: uuid.UUID
    team_role: Literal["lead", "member"]
    email: str
    full_name: str
    org_role: str | None = None


class EscalationStepCreate(BaseModel):
    step_order: int = Field(ge=1, le=20)
    delay_minutes: int = Field(default=0, ge=0, le=10080)
    target_type: Literal["user", "team", "all_responders"]
    target_id: uuid.UUID | None = None

    @field_validator("target_id", mode="after")
    @classmethod
    def _clean_target_id(cls, value: uuid.UUID | None) -> uuid.UUID | None:
        return value

    def validate_target_binding(self) -> None:
        if self.target_type in {"user", "team"} and self.target_id is None:
            raise ValueError(f"target_id is required when target_type is '{self.target_type}'")
        if self.target_type == "all_responders":
            self.target_id = None


class EscalationStepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    policy_id: uuid.UUID
    step_order: int
    delay_minutes: int
    target_type: Literal["user", "team", "all_responders"]
    target_id: uuid.UUID | None = None


def _validate_policy_steps(steps: list[EscalationStepCreate]) -> list[EscalationStepCreate]:
    seen_orders: set[int] = set()
    for step in steps:
        step.validate_target_binding()
        if step.step_order in seen_orders:
            raise ValueError(f"Duplicate step_order {step.step_order} in escalation policy")
        seen_orders.add(step.step_order)
    return sorted(steps, key=lambda s: s.step_order)


class EscalationPolicyCreate(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    steps: list[EscalationStepCreate] = Field(min_length=1, max_length=10)

    @field_validator("steps", mode="after")
    @classmethod
    def _check_steps(cls, value: list[EscalationStepCreate]) -> list[EscalationStepCreate]:
        return _validate_policy_steps(value)


class EscalationPolicyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    steps: list[EscalationStepCreate] | None = Field(default=None, min_length=1, max_length=10)

    @field_validator("steps", mode="after")
    @classmethod
    def _check_steps(
        cls,
        value: list[EscalationStepCreate] | None,
    ) -> list[EscalationStepCreate] | None:
        return _validate_policy_steps(value) if value is not None else None


class EscalationPolicyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None = None
    steps: list[EscalationStepOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
