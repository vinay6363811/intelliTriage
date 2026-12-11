"""Organization-scoped escalation policy, service/team catalog CRUD & timed escalation."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

import structlog
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.event_bus import event_bus
from app.core.exceptions import ConflictError, NotFoundError
from app.models.incident import Incident, IncidentTimeline
from app.models.organization import Organization, OrganizationMembership
from app.models.service import EscalationPolicy, EscalationStep, Service, ServiceDependency
from app.models.user import Team, TeamMember, User
from app.schemas.rules import (
    EscalationPolicyCreate,
    EscalationPolicyUpdate,
    EscalationStepCreate,
    ServiceUpdate,
    TeamMemberAddRequest,
    TeamMemberOut,
    TeamUpdate,
)
from app.services.audit_service import record_audit_log
from app.services.notification_service import dispatch_push_for_incident_background
from app.services.slack_service import dispatch_slack_for_incident_background

logger = structlog.get_logger(__name__)


async def _ensure_org_team(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    team_id: uuid.UUID,
) -> Team:
    team = (
        await db.execute(
            select(Team).where(Team.id == team_id, Team.organization_id == organization_id)
        )
    ).scalar_one_or_none()
    if team is None:
        raise NotFoundError("Team not found in organization")
    return team


async def _ensure_org_policy(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    policy_id: uuid.UUID,
    with_steps: bool = False,
) -> EscalationPolicy:
    stmt = (
        select(EscalationPolicy)
        .where(
            EscalationPolicy.id == policy_id,
            EscalationPolicy.organization_id == organization_id,
        )
        .execution_options(populate_existing=True)
    )
    if with_steps:
        stmt = stmt.options(selectinload(EscalationPolicy.steps))
    policy = (await db.execute(stmt)).scalar_one_or_none()
    if policy is None:
        raise NotFoundError("Escalation policy not found in organization")
    return policy


async def _ensure_active_org_user(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
) -> tuple[User, OrganizationMembership]:
    row = (
        await db.execute(
            select(User, OrganizationMembership)
            .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
            .where(
                User.id == user_id,
                User.is_active.is_(True),
                OrganizationMembership.organization_id == organization_id,
                OrganizationMembership.is_active.is_(True),
            )
        )
    ).first()
    if row is None:
        raise NotFoundError("Target user is not an active member of this organization")
    return row[0], row[1]


async def _validate_escalation_steps(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    steps: list[EscalationStepCreate],
) -> None:
    for step in steps:
        if step.target_type == "user":
            if step.target_id is None:
                raise NotFoundError("Escalation step user target is required")
            await _ensure_active_org_user(
                db, organization_id=organization_id, user_id=step.target_id
            )
        elif step.target_type == "team":
            if step.target_id is None:
                raise NotFoundError("Escalation step team target is required")
            await _ensure_org_team(db, organization_id=organization_id, team_id=step.target_id)


async def list_escalation_policies(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
) -> list[EscalationPolicy]:
    res = await db.execute(
        select(EscalationPolicy)
        .options(selectinload(EscalationPolicy.steps))
        .where(EscalationPolicy.organization_id == organization_id)
        .order_by(EscalationPolicy.name.asc())
    )
    return list(res.scalars().all())


async def create_escalation_policy(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    payload: EscalationPolicyCreate,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> EscalationPolicy:
    clean_name = payload.name.strip()
    existing = (
        await db.execute(
            select(EscalationPolicy.id).where(
                EscalationPolicy.organization_id == organization_id,
                EscalationPolicy.name == clean_name,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(f"Escalation policy '{clean_name}' already exists")

    await _validate_escalation_steps(db, organization_id=organization_id, steps=payload.steps)

    policy = EscalationPolicy(
        organization_id=organization_id,
        name=clean_name,
        description=payload.description,
    )
    db.add(policy)
    await db.flush()

    for step in payload.steps:
        db.add(
            EscalationStep(
                organization_id=organization_id,
                policy_id=policy.id,
                step_order=step.step_order,
                delay_minutes=step.delay_minutes,
                target_type=step.target_type,
                target_id=step.target_id,
            )
        )

    created_policy_id = policy.id
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="escalation_policy.created",
        resource_type="escalation_policy",
        resource_id=str(created_policy_id),
        changes={"name": clean_name, "step_count": len(payload.steps)},
    )
    await db.commit()
    return await _ensure_org_policy(
        db, organization_id=organization_id, policy_id=created_policy_id, with_steps=True
    )


async def update_escalation_policy(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    policy_id: uuid.UUID,
    payload: EscalationPolicyUpdate,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> EscalationPolicy:
    policy = await _ensure_org_policy(
        db, organization_id=organization_id, policy_id=policy_id, with_steps=True
    )
    updates = payload.model_dump(exclude_unset=True)

    if "name" in updates and updates["name"] is not None:
        clean_name = updates["name"].strip()
        conflict = (
            await db.execute(
                select(EscalationPolicy.id).where(
                    EscalationPolicy.organization_id == organization_id,
                    EscalationPolicy.name == clean_name,
                    EscalationPolicy.id != policy.id,
                )
            )
        ).scalar_one_or_none()
        if conflict is not None:
            raise ConflictError(f"Escalation policy '{clean_name}' already exists")
        policy.name = clean_name

    if "description" in updates:
        policy.description = updates["description"]

    if payload.steps is not None:
        await _validate_escalation_steps(
            db, organization_id=organization_id, steps=payload.steps
        )
        await db.execute(
            delete(EscalationStep).where(
                EscalationStep.policy_id == policy.id,
                EscalationStep.organization_id == organization_id,
            )
        )
        await db.flush()
        for step in payload.steps:
            db.add(
                EscalationStep(
                    organization_id=organization_id,
                    policy_id=policy.id,
                    step_order=step.step_order,
                    delay_minutes=step.delay_minutes,
                    target_type=step.target_type,
                    target_id=step.target_id,
                )
            )

    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="escalation_policy.updated",
        resource_type="escalation_policy",
        resource_id=str(policy_id),
        changes=payload.model_dump(exclude_unset=True, mode="json"),
    )
    await db.commit()
    return await _ensure_org_policy(
        db, organization_id=organization_id, policy_id=policy_id, with_steps=True
    )


async def delete_escalation_policy(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    policy_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> None:
    policy = await _ensure_org_policy(db, organization_id=organization_id, policy_id=policy_id)

    # Cancel scheduled escalations on incidents bound to services using this policy
    svc_ids_res = await db.execute(
        select(Service.id).where(
            Service.organization_id == organization_id,
            Service.escalation_policy_id == policy.id,
        )
    )
    svc_ids = list(svc_ids_res.scalars().all())
    if svc_ids:
        await db.execute(
            update(Incident)
            .where(
                Incident.organization_id == organization_id,
                Incident.service_id.in_(svc_ids),
                Incident.next_escalation_at.is_not(None),
            )
            .values(next_escalation_at=None)
        )

    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="escalation_policy.deleted",
        resource_type="escalation_policy",
        resource_id=str(policy.id),
        changes={"name": policy.name},
    )
    await db.delete(policy)
    await db.commit()


async def update_service_record(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    service_id: uuid.UUID,
    payload: ServiceUpdate,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> Service:
    service = (
        await db.execute(
            select(Service).where(
                Service.id == service_id,
                Service.organization_id == organization_id,
            )
        )
    ).scalar_one_or_none()
    if service is None:
        raise NotFoundError("Service not found")

    updates = payload.model_dump(exclude_unset=True)
    if updates.get("owner_team_id") is not None:
        await _ensure_org_team(
            db, organization_id=organization_id, team_id=updates["owner_team_id"]
        )
    if updates.get("escalation_policy_id") is not None:
        await _ensure_org_policy(
            db, organization_id=organization_id, policy_id=updates["escalation_policy_id"]
        )

    for field, val in updates.items():
        if field == "name" and isinstance(val, str):
            setattr(service, field, val.strip())
        else:
            setattr(service, field, val)

    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="service.updated",
        resource_type="service",
        resource_id=str(service.id),
        changes=payload.model_dump(exclude_unset=True, mode="json"),
    )
    await db.commit()
    await db.refresh(service)
    return service


async def delete_service_record(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    service_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> None:
    service = (
        await db.execute(
            select(Service).where(
                Service.id == service_id,
                Service.organization_id == organization_id,
            )
        )
    ).scalar_one_or_none()
    if service is None:
        raise NotFoundError("Service not found")

    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="service.deleted",
        resource_type="service",
        resource_id=str(service.id),
        changes={"slug": service.slug},
    )
    await db.delete(service)
    await db.commit()


async def delete_service_dependency_record(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    dependency_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> None:
    dep = (
        await db.execute(
            select(ServiceDependency).where(
                ServiceDependency.id == dependency_id,
                ServiceDependency.organization_id == organization_id,
            )
        )
    ).scalar_one_or_none()
    if dep is None:
        raise NotFoundError("Service dependency edge not found")

    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="service_dependency.deleted",
        resource_type="service_dependency",
        resource_id=str(dep.id),
    )
    await db.delete(dep)
    await db.commit()


async def update_team_record(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    team_id: uuid.UUID,
    payload: TeamUpdate,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> Team:
    team = await _ensure_org_team(db, organization_id=organization_id, team_id=team_id)
    updates = payload.model_dump(exclude_unset=True)
    if updates.get("name") is not None:
        clean_name = updates["name"].strip()
        conflict = (
            await db.execute(
                select(Team.id).where(
                    Team.organization_id == organization_id,
                    Team.name == clean_name,
                    Team.id != team.id,
                )
            )
        ).scalar_one_or_none()
        if conflict is not None:
            raise ConflictError(f"Team '{clean_name}' already exists")
        team.name = clean_name
    if "description" in updates:
        team.description = updates["description"]

    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="team.updated",
        resource_type="team",
        resource_id=str(team.id),
        changes=payload.model_dump(exclude_unset=True, mode="json"),
    )
    await db.commit()
    await db.refresh(team)
    return team


async def delete_team_record(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    team_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> None:
    team = await _ensure_org_team(db, organization_id=organization_id, team_id=team_id)
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="team.deleted",
        resource_type="team",
        resource_id=str(team.id),
        changes={"slug": team.slug},
    )
    await db.delete(team)
    await db.commit()


async def list_team_members(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    team_id: uuid.UUID,
) -> list[TeamMemberOut]:
    await _ensure_org_team(db, organization_id=organization_id, team_id=team_id)
    rows = (
        await db.execute(
            select(TeamMember, User, OrganizationMembership.role)
            .join(User, User.id == TeamMember.user_id)
            .outerjoin(
                OrganizationMembership,
                (OrganizationMembership.user_id == TeamMember.user_id)
                & (OrganizationMembership.organization_id == TeamMember.organization_id),
            )
            .where(
                TeamMember.team_id == team_id,
                TeamMember.organization_id == organization_id,
            )
            .order_by(User.full_name.asc())
        )
    ).all()
    return [
        TeamMemberOut(
            team_id=tm.team_id,
            user_id=tm.user_id,
            team_role=cast(Literal["lead", "member"], tm.team_role),
            email=u.email,
            full_name=u.full_name,
            org_role=org_role,
        )
        for tm, u, org_role in rows
    ]


async def add_team_member(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    team_id: uuid.UUID,
    payload: TeamMemberAddRequest,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> TeamMemberOut:
    await _ensure_org_team(db, organization_id=organization_id, team_id=team_id)
    user, membership = await _ensure_active_org_user(
        db, organization_id=organization_id, user_id=payload.user_id
    )
    existing = (
        await db.execute(
            select(TeamMember).where(
                TeamMember.team_id == team_id,
                TeamMember.user_id == payload.user_id,
                TeamMember.organization_id == organization_id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError("User is already a member of this team")

    tm = TeamMember(
        team_id=team_id,
        user_id=payload.user_id,
        organization_id=organization_id,
        team_role=payload.team_role,
    )
    db.add(tm)
    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="team_member.added",
        resource_type="team",
        resource_id=str(team_id),
        changes={"user_id": str(payload.user_id), "team_role": payload.team_role},
    )
    await db.commit()
    return TeamMemberOut(
        team_id=team_id,
        user_id=user.id,
        team_role=payload.team_role,
        email=user.email,
        full_name=user.full_name,
        org_role=membership.role,
    )


async def remove_team_member(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    team_id: uuid.UUID,
    user_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> None:
    await _ensure_org_team(db, organization_id=organization_id, team_id=team_id)
    tm = (
        await db.execute(
            select(TeamMember).where(
                TeamMember.team_id == team_id,
                TeamMember.user_id == user_id,
                TeamMember.organization_id == organization_id,
            )
        )
    ).scalar_one_or_none()
    if tm is None:
        raise NotFoundError("Team member not found")

    await record_audit_log(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="team_member.removed",
        resource_type="team",
        resource_id=str(team_id),
        changes={"user_id": str(user_id)},
    )
    await db.delete(tm)
    await db.commit()


async def compute_initial_next_escalation(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    service_id: uuid.UUID | None,
    base_time: datetime | None = None,
) -> datetime | None:
    """Compute initial scheduled escalation timestamp from Service.escalation_policy_id step 1."""
    if service_id is None or not isinstance(db, AsyncSession):
        return None
    svc = (
        await db.execute(
            select(Service).where(
                Service.id == service_id,
                Service.organization_id == organization_id,
            )
        )
    ).scalar_one_or_none()
    if svc is None or not isinstance(svc.escalation_policy_id, uuid.UUID):
        return None
    first_step = (
        await db.execute(
            select(EscalationStep)
            .where(
                EscalationStep.policy_id == svc.escalation_policy_id,
                EscalationStep.organization_id == organization_id,
            )
            .order_by(EscalationStep.step_order.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if first_step is None or not isinstance(first_step.delay_minutes, int):
        return None
    anchor = base_time or datetime.now(UTC)
    return anchor + timedelta(minutes=first_step.delay_minutes)


async def _resolve_step_target_users(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    step: EscalationStep,
) -> list[uuid.UUID]:
    base_filter = (
        select(User.id)
        .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
        .join(Organization, Organization.id == OrganizationMembership.organization_id)
        .where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.is_active.is_(True),
            User.is_active.is_(True),
            Organization.status == "active",
        )
    )
    if step.target_type == "user":
        if step.target_id is None:
            return []
        res = await db.execute(base_filter.where(User.id == step.target_id))
        return list(res.scalars().all())
    if step.target_type == "team":
        if step.target_id is None:
            return []
        res = await db.execute(
            base_filter.join(
                TeamMember,
                (TeamMember.user_id == User.id)
                & (TeamMember.organization_id == organization_id),
            )
            .join(
                Team,
                (Team.id == TeamMember.team_id) & (Team.organization_id == organization_id),
            )
            .where(Team.id == step.target_id)
        )
        return list(res.scalars().all())
    res = await db.execute(
        base_filter.where(OrganizationMembership.role.in_(["org_admin", "engineer"]))
    )
    return list(res.scalars().all())


async def execute_due_escalations(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Advance due triggered incidents to the next escalation policy step inside a locked TX."""
    current_now = now or datetime.now(UTC)
    due_stmt = (
        select(Incident)
        .where(Incident.status == "triggered")
        .where(Incident.next_escalation_at.is_not(None))
        .where(Incident.next_escalation_at <= current_now)
        .with_for_update(skip_locked=True)
    )
    due_incidents = list((await db.execute(due_stmt)).scalars().all())
    dispatches: list[dict[str, Any]] = []

    for inc in due_incidents:
        if inc.service_id is None:
            inc.next_escalation_at = None
            continue
        svc = (
            await db.execute(
                select(Service).where(
                    Service.id == inc.service_id,
                    Service.organization_id == inc.organization_id,
                )
            )
        ).scalar_one_or_none()
        if svc is None or svc.escalation_policy_id is None:
            inc.next_escalation_at = None
            continue

        policy = (
            await db.execute(
                select(EscalationPolicy)
                .options(selectinload(EscalationPolicy.steps))
                .where(
                    EscalationPolicy.id == svc.escalation_policy_id,
                    EscalationPolicy.organization_id == inc.organization_id,
                )
            )
        ).scalar_one_or_none()
        if policy is None:
            inc.next_escalation_at = None
            continue

        remaining = sorted(
            [s for s in policy.steps if s.step_order > inc.escalation_step],
            key=lambda s: s.step_order,
        )
        if not remaining:
            inc.next_escalation_at = None
            continue

        current_step = remaining[0]
        next_step = remaining[1] if len(remaining) > 1 else None
        inc.escalation_step = current_step.step_order
        inc.next_escalation_at = (
            current_now + timedelta(minutes=next_step.delay_minutes)
            if next_step is not None
            else None
        )

        target_user_ids = await _resolve_step_target_users(
            db, organization_id=inc.organization_id, step=current_step
        )
        if (
            inc.assigned_to is None
            and current_step.target_type == "user"
            and len(target_user_ids) == 1
        ):
            inc.assigned_to = target_user_ids[0]

        db.add(
            IncidentTimeline(
                organization_id=inc.organization_id,
                incident_id=inc.id,
                actor_type="system",
                action="policy_escalated",
                details={
                    "policy_id": str(policy.id),
                    "policy_name": policy.name,
                    "step_order": current_step.step_order,
                    "target_type": current_step.target_type,
                    "target_id": str(current_step.target_id) if current_step.target_id else None,
                    "target_user_ids": [str(uid) for uid in target_user_ids],
                },
            )
        )
        await record_audit_log(
            db,
            organization_id=inc.organization_id,
            actor_user_id=None,
            actor_ip=None,
            action="incident.escalated",
            resource_type="incident",
            resource_id=str(inc.id),
            changes={
                "policy_id": str(policy.id),
                "step_order": current_step.step_order,
                "target_type": current_step.target_type,
                "recipient_count": len(target_user_ids),
            },
        )
        await event_bus.publish_in_tx(
            db,
            "incident.escalated",
            {
                "organization_id": str(inc.organization_id),
                "id": str(inc.id),
                "incident_id": str(inc.id),
                "status": inc.status,
                "severity": inc.severity,
                "escalation_step": inc.escalation_step,
                "policy_id": str(policy.id),
                "service_id": str(inc.service_id),
            },
        )
        dispatches.append(
            {
                "incident_id": inc.id,
                "organization_id": inc.organization_id,
                "step_order": current_step.step_order,
                "policy_name": policy.name,
                "target_user_ids": target_user_ids,
            }
        )

    return dispatches


async def dispatch_escalation_notifications(dispatches: list[dict[str, Any]]) -> None:
    """Dispatch deduplicated step-scoped Slack and Web Push notifications after commit."""
    for item in dispatches:
        inc_id = cast(uuid.UUID, item["incident_id"])
        step_order = int(item["step_order"])
        target_user_ids = cast(list[uuid.UUID], item["target_user_ids"])
        policy_name = str(item["policy_name"])
        dedup_ctx = f"step-{step_order}"

        await dispatch_slack_for_incident_background(
            inc_id,
            "escalated",
            dedup_context=dedup_ctx,
        )
        await dispatch_push_for_incident_background(
            inc_id,
            "escalated",
            target_user_ids=target_user_ids,
            dedup_context=dedup_ctx,
            extra_note=f"Policy '{policy_name}' step {step_order}",
        )
