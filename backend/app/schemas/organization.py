"""Schemas for company registration, email verification, password reset & org onboarding."""

import re
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.security import validate_password_strength

_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_HTTP_URL_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)
_BASIC_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def slugify_company_name(name: str) -> str:
    """Derive a clean lowercase URL-safe workspace slug from company name."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    return cleaned[:64] if len(cleaned) >= 2 else ""


class OrganizationSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    status: str
    is_default: bool
    onboarding_completed: bool
    my_role: str | None = None


class OrganizationProfileData(BaseModel):
    industry: str | None = Field(default=None, max_length=128)
    company_size: str | None = Field(default=None, max_length=64)
    primary_region: str | None = Field(default=None, max_length=64)
    timezone: str = Field(default="UTC", max_length=64)
    support_email: str | None = Field(default=None, max_length=255)
    website: str | None = Field(default=None, max_length=255)


class OrganizationSettingsData(BaseModel):
    correlation_window_seconds: int = Field(default=1800, ge=30, le=86400)
    auto_resolve_grace_seconds: int = Field(default=60, ge=0, le=3600)
    alert_retention_days: int = Field(default=30, ge=1, le=365)
    slack_notifications_enabled: bool = True
    webpush_enabled: bool = True


class OrganizationOut(OrganizationSummaryOut):
    profile: dict[str, object] = Field(default_factory=dict)
    settings: dict[str, object] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class CompanyRegisterRequest(BaseModel):
    company_name: str = Field(min_length=2, max_length=128)
    company_slug: str | None = Field(default=None, max_length=64)
    official_email: str = Field(min_length=5, max_length=255)
    admin_name: str = Field(min_length=2, max_length=255)
    password: str = Field(min_length=10, max_length=256)
    industry: str | None = Field(default=None, max_length=128)
    company_size: str | None = Field(default=None, max_length=64)
    timezone: str = Field(default="UTC", max_length=64)

    @field_validator("official_email", mode="after")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        clean = value.strip().lower()
        if not _BASIC_EMAIL_RE.fullmatch(clean):
            raise ValueError("Enter a valid official work email address")
        return clean

    @field_validator("company_slug", mode="after")
    @classmethod
    def _validate_slug(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        clean = value.strip().lower()
        if not _SLUG_RE.fullmatch(clean):
            raise ValueError(
                "Workspace slug must contain lowercase letters, numbers, and single hyphens"
            )
        return clean

    @field_validator("password", mode="after")
    @classmethod
    def _check_password(cls, value: str) -> str:
        return validate_password_strength(value)


class CompanyRegisterResponse(BaseModel):
    accepted: bool
    requires_verification: bool
    email_sent: bool
    delivery_mode: Literal["smtp", "manual_dev_preview", "not_configured"]
    message: str
    company_slug: str | None = None
    dev_verification_token: str | None = None
    verification_path: str | None = None


class VerifyEmailRequest(BaseModel):
    token: str = Field(min_length=16, max_length=512)


class VerifyEmailResponse(BaseModel):
    verified: bool
    message: str
    organization: OrganizationSummaryOut
    admin_email: str


class ResendVerificationRequest(BaseModel):
    official_email: str = Field(min_length=5, max_length=255)


class PasswordResetRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)


class PasswordResetConfirmRequest(BaseModel):
    token: str = Field(min_length=16, max_length=512)
    new_password: str = Field(min_length=10, max_length=256)

    @field_validator("new_password", mode="after")
    @classmethod
    def _check_password(cls, value: str) -> str:
        return validate_password_strength(value)


class GenericAcceptedResponse(BaseModel):
    accepted: bool = True
    email_sent: bool = False
    delivery_mode: Literal["smtp", "not_configured", "smtp_error"] = "not_configured"
    message: str


class OrganizationProfileUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=128)
    industry: str | None = Field(default=None, max_length=128)
    company_size: str | None = Field(default=None, max_length=64)
    primary_region: str | None = Field(default=None, max_length=64)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    support_email: str | None = Field(default=None, max_length=255)
    website: str | None = Field(default=None, max_length=255)

    @field_validator("website", mode="after")
    @classmethod
    def _check_website(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        clean = value.strip()
        if not _HTTP_URL_RE.fullmatch(clean):
            raise ValueError("Website URL must start with http:// or https://")
        return clean

    @field_validator("support_email", mode="after")
    @classmethod
    def _check_support_email(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        clean = value.strip().lower()
        if not _BASIC_EMAIL_RE.fullmatch(clean):
            raise ValueError("Support email must be a valid email address")
        return clean


class OrganizationSettingsUpdate(BaseModel):
    correlation_window_seconds: int | None = Field(default=None, ge=30, le=86400)
    auto_resolve_grace_seconds: int | None = Field(default=None, ge=0, le=3600)
    alert_retention_days: int | None = Field(default=None, ge=1, le=365)
    slack_notifications_enabled: bool | None = None
    webpush_enabled: bool | None = None


class OnboardingCompleteRequest(BaseModel):
    industry: str | None = Field(default=None, max_length=128)
    company_size: str | None = Field(default=None, max_length=64)
    primary_region: str | None = Field(default=None, max_length=64)
    timezone: str | None = Field(default="UTC", max_length=64)
    initial_team_name: str | None = Field(default=None, max_length=128)
    initial_service_name: str | None = Field(default=None, max_length=128)
    initial_service_slug: str | None = Field(default=None, max_length=64)
    initial_service_severity: Literal["P1", "P2", "P3", "P4"] = "P1"
    correlation_window_seconds: int | None = Field(default=1800, ge=30, le=86400)
    auto_resolve_grace_seconds: int | None = Field(default=60, ge=0, le=3600)
    generate_initial_api_key: bool = True

    @field_validator("initial_service_slug", mode="after")
    @classmethod
    def _check_service_slug(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        clean = value.strip().lower()
        if not _SLUG_RE.fullmatch(clean):
            raise ValueError("Service slug must use lowercase letters, numbers, and hyphens")
        return clean


class OnboardingCompleteResponse(BaseModel):
    organization: OrganizationOut
    created_team_slug: str | None = None
    created_service_slug: str | None = None
    initial_api_key_plaintext: str | None = None
    initial_api_key_prefix: str | None = None
