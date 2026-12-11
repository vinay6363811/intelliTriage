"""Immutable security and governance audit trail helper."""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notification import AuditLog
from app.models.organization import LEGACY_ORG_ID


async def record_audit_log(
    db: AsyncSession,
    *,
    actor_user_id: uuid.UUID | None,
    actor_ip: str | None,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    changes: dict[str, Any] | None = None,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> AuditLog:
    """Append an organization-scoped immutable audit log entry inside the current DB session."""
    entry = AuditLog(
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        changes=changes or {},
    )
    db.add(entry)
    return entry
