"""Alert silence rule evaluation and management."""

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.models.alert import SilenceRule
from app.models.organization import LEGACY_ORG_ID
from app.schemas.alert import SilenceCreate
from app.services.audit_service import record_audit_log


def alert_matches_silence(labels: dict[str, str], matchers: list[dict[str, Any]]) -> bool:
    """Return True if all silence matchers evaluate true against alert labels."""
    if not matchers:
        return False
    for matcher in matchers:
        key = str(matcher.get("name", ""))
        expected = str(matcher.get("value", ""))
        is_regex = bool(matcher.get("is_regex", False))
        actual = labels.get(key)
        if actual is None:
            return False
        if is_regex:
            try:
                if re.fullmatch(expected, actual) is None:
                    return False
            except re.error:
                return False
        elif actual != expected:
            return False
    return True


async def get_active_silences(
    db: AsyncSession,
    now: datetime | None = None,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> list[SilenceRule]:
    """Fetch currently active and non-expired silence rules for an organization."""
    current = now or datetime.now(UTC)
    stmt = (
        select(SilenceRule)
        .where(SilenceRule.organization_id == organization_id)
        .where(SilenceRule.is_active.is_(True))
        .where(SilenceRule.starts_at <= current)
        .where(SilenceRule.ends_at >= current)
    )
    res = await db.execute(stmt)
    return list(res.scalars().all())


def find_matching_silence(
    labels: dict[str, str],
    silences: list[SilenceRule],
) -> SilenceRule | None:
    """Return first matching active silence rule, if any."""
    for rule in silences:
        if alert_matches_silence(labels, rule.matchers):
            return rule
    return None


async def list_silences(
    db: AsyncSession,
    include_expired: bool = False,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> list[SilenceRule]:
    stmt = (
        select(SilenceRule)
        .where(SilenceRule.organization_id == organization_id)
        .order_by(SilenceRule.ends_at.desc())
    )
    if not include_expired:
        now = datetime.now(UTC)
        stmt = stmt.where(SilenceRule.is_active.is_(True)).where(SilenceRule.ends_at >= now)
    res = await db.execute(stmt)
    return list(res.scalars().all())


async def create_silence(
    db: AsyncSession,
    payload: SilenceCreate,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> SilenceRule:
    if payload.ends_at <= payload.starts_at:
        raise ConflictError("Silence ends_at must be after starts_at")

    rule = SilenceRule(
        organization_id=organization_id,
        name=payload.name.strip(),
        matchers=[m.model_dump() for m in payload.matchers],
        starts_at=payload.starts_at,
        ends_at=payload.ends_at,
        reason=payload.reason.strip(),
        created_by=actor_user_id,
        is_active=True,
    )
    db.add(rule)
    await db.flush()
    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="silence.created",
        resource_type="silence_rule",
        resource_id=str(rule.id),
        changes={"name": rule.name, "ends_at": rule.ends_at.isoformat()},
        organization_id=organization_id,
    )
    await db.commit()
    await db.refresh(rule)
    return rule


async def expire_silence(
    db: AsyncSession,
    silence_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
    *,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> SilenceRule:
    res = await db.execute(
        select(SilenceRule)
        .where(SilenceRule.id == silence_id)
        .where(SilenceRule.organization_id == organization_id)
    )
    rule = res.scalar_one_or_none()
    if rule is None:
        raise NotFoundError("Silence rule not found")
    rule.is_active = False
    rule.ends_at = datetime.now(UTC)
    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="silence.expired",
        resource_type="silence_rule",
        resource_id=str(rule.id),
        organization_id=organization_id,
    )
    await db.commit()
    await db.refresh(rule)
    return rule
