"""Authentication, user management, and API key schemas."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.security import validate_password_strength
from app.schemas.organization import OrganizationSummaryOut

UserRole = Literal["admin", "responder", "viewer"]


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=256)
    device_info: str | None = Field(default=None, max_length=255)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str
    role: UserRole
    is_active: bool
    timezone: str
    last_login_at: datetime | None = None
    created_at: datetime
    organization: OrganizationSummaryOut | None = None


class UserCreate(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    full_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=10, max_length=256)
    role: UserRole = "responder"
    timezone: str = Field(default="UTC", max_length=64)

    @field_validator("password", mode="after")
    @classmethod
    def _check_password(cls, value: str) -> str:
        return validate_password_strength(value)


class UserUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=255)
    role: UserRole | None = None
    is_active: bool | None = None
    timezone: str | None = Field(default=None, max_length=64)
    password: str | None = Field(default=None, min_length=10, max_length=256)

    @field_validator("password", mode="after")
    @classmethod
    def _check_optional_password(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_password_strength(value)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=10, max_length=256)

    @field_validator("new_password", mode="after")
    @classmethod
    def _check_new_password(cls, value: str) -> str:
        return validate_password_strength(value)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut
    organization: OrganizationSummaryOut | None = None


class WSTicketResponse(BaseModel):
    ticket: str
    expires_in: int


_ALLOWED_API_KEY_SCOPES = {"ingest:alerts", "metrics:read"}


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    scopes: list[str] = Field(
        default_factory=lambda: ["ingest:alerts"],
        min_length=1,
        max_length=4,
    )
    enable_hmac: bool = False
    expires_at: datetime | None = None

    @field_validator("scopes", mode="after")
    @classmethod
    def _validate_scopes(cls, value: list[str]) -> list[str]:
        invalid = [s for s in value if s not in _ALLOWED_API_KEY_SCOPES]
        if invalid:
            raise ValueError(f"Unsupported API key scope(s): {', '.join(invalid)}")
        return list(dict.fromkeys(value))


class ApiKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    key_prefix: str
    scopes: list[str]
    is_active: bool
    has_hmac: bool = False
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    created_at: datetime


class ApiKeyCreatedOut(ApiKeyOut):
    plaintext_key: str
    hmac_secret: str | None = None
