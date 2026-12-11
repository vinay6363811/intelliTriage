"""Alert, alert event, and silence rule schemas."""

import re
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

_REDOS_PATTERN = re.compile(r"\([^)]*[+*][^)]*\)\s*[+*]")


def validate_safe_regex(pattern: str) -> str:
    """Validate regex length, catastrophic backtracking, and syntax."""
    if len(pattern) > 200:
        raise ValueError("Regex pattern must be <= 200 characters")
    if _REDOS_PATTERN.search(pattern):
        raise ValueError("Unsafe nested quantifier regex rejected")
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError("Invalid regex pattern") from exc
    return pattern


class AlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    incident_id: uuid.UUID | None = None
    fingerprint: str
    dedup_key: str
    alert_name: str
    status: Literal["firing", "resolved", "suppressed", "expired"]
    severity: Literal["critical", "high", "warning", "info"]
    source: str
    labels: dict[str, Any]
    annotations: dict[str, Any]
    generator_url: str | None = None
    starts_at: datetime
    ends_at: datetime | None = None
    occurrence_count: int
    duplicate_count: int = 0
    is_flapping: bool
    first_seen_at: datetime
    last_seen_at: datetime

    @model_validator(mode="after")
    def _compute_duplicates(self) -> "AlertOut":
        self.duplicate_count = max(0, self.occurrence_count - 1)
        return self


class AlertEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    alert_id: uuid.UUID | None = None
    incident_id: uuid.UUID | None = None
    event_type: str
    payload: dict[str, Any]
    received_at: datetime


class SilenceMatcher(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    value: str = Field(min_length=1, max_length=512)
    is_regex: bool = False

    @model_validator(mode="after")
    def _validate_regex_safety(self) -> "SilenceMatcher":
        if self.is_regex:
            validate_safe_regex(self.value)
        return self


class SilenceCreate(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    matchers: list[SilenceMatcher] = Field(min_length=1, max_length=20)
    starts_at: datetime
    ends_at: datetime
    reason: str = Field(min_length=3, max_length=2000)


class SilenceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    matchers: list[dict[str, Any]]
    starts_at: datetime
    ends_at: datetime
    reason: str
    created_by: uuid.UUID | None = None
    is_active: bool
    created_at: datetime
