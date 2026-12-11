"""Pydantic schemas for Phase D organization team memberships, invitations, and org switching."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.security import validate_password_strength

OrgRoleLiteral = Literal["org_admin", "engineer", "viewer"]


def _clean_email(value: str) -> str:
    clean = value.strip().lower()
    if "@" not in clean or "." not in clean.split("@", 1)[-1] or " " in clean:
        raise ValueError("Enter a valid work email address")
    return clean


class OrganizationMemberOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    organization_id: uuid.UUID
    email: str
    full_name: str
    role: OrgRoleLiteral
    is_active: bool
    user_is_active: bool
    invited_by: uuid.UUID | None = None
    joined_at: datetime
    last_login_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class MemberRoleUpdateRequest(BaseModel):
    role: OrgRoleLiteral | None = None
    is_active: bool | None = None


class OrganizationInvitationCreateRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    role: OrgRoleLiteral = "engineer"

    @field_validator("email", mode="after")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        return _clean_email(value)


class OrganizationInvitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    email: str
    role: OrgRoleLiteral
    status: str
    invited_by: uuid.UUID | None = None
    invited_by_email: str | None = None
    accepted_by: uuid.UUID | None = None
    expires_at: datetime
    accepted_at: datetime | None = None
    revoked_at: datetime | None = None
    created_at: datetime


class OrganizationInvitationCreateResponse(BaseModel):
    invitation: OrganizationInvitationOut
    email_sent: bool
    delivery_mode: Literal["smtp", "manual_dev_preview", "not_configured"]
    message: str
    dev_invitation_token: str | None = None
    invite_path: str | None = None


class InvitationPreviewRequest(BaseModel):
    token: str = Field(min_length=16, max_length=512)


class InvitationPreviewResponse(BaseModel):
    valid: bool
    email: str
    role: OrgRoleLiteral
    organization_id: uuid.UUID
    organization_name: str
    organization_slug: str
    expires_at: datetime
    existing_user_exists: bool


class InvitationAcceptRequest(BaseModel):
    token: str = Field(min_length=16, max_length=512)
    full_name: str | None = Field(default=None, min_length=2, max_length=255)
    password: str | None = Field(default=None, min_length=1, max_length=256)

    @field_validator("password", mode="after")
    @classmethod
    def _validate_pw(cls, value: str | None) -> str | None:
        return value


class InvitationAcceptResponse(BaseModel):
    accepted: bool
    linked_existing_user: bool
    message: str
    user_id: uuid.UUID
    email: str
    full_name: str
    role: OrgRoleLiteral
    organization_id: uuid.UUID
    organization_name: str
    organization_slug: str


class SwitchOrganizationRequest(BaseModel):
    organization_id: uuid.UUID


__all__ = [
    "InvitationAcceptRequest",
    "InvitationAcceptResponse",
    "InvitationPreviewRequest",
    "InvitationPreviewResponse",
    "MemberRoleUpdateRequest",
    "OrgRoleLiteral",
    "OrganizationInvitationCreateRequest",
    "OrganizationInvitationCreateResponse",
    "OrganizationInvitationOut",
    "OrganizationMemberOut",
    "SwitchOrganizationRequest",
    "validate_password_strength",
]
