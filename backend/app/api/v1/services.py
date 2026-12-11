"""Service catalog, on-call team roster, and escalation policy endpoints."""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantContext, get_client_ip, get_tenant_context, require_tenant_roles
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.db.session import get_db
from app.models.service import EscalationPolicy, Service, ServiceDependency
from app.models.user import Team
from app.schemas.rules import (
    EscalationPolicyCreate,
    EscalationPolicyOut,
    EscalationPolicyUpdate,
    ServiceCreate,
    ServiceOut,
    ServiceUpdate,
    TeamCreate,
    TeamMemberAddRequest,
    TeamMemberOut,
    TeamOut,
    TeamUpdate,
)
from app.services.audit_service import record_audit_log
from app.services.escalation_service import (
    add_team_member,
    create_escalation_policy,
    delete_escalation_policy,
    delete_service_dependency_record,
    delete_service_record,
    delete_team_record,
    list_escalation_policies,
    list_team_members,
    remove_team_member,
    update_escalation_policy,
    update_service_record,
    update_team_record,
)

router = APIRouter(tags=["services"])


class ServiceDependencyCreate(BaseModel):
    service_id: str
    depends_on_service_id: str
    dependency_type: Literal["hard", "soft"] = "hard"


class ServiceDependencyOut(BaseModel):
    id: str
    service_id: str
    depends_on_service_id: str
    dependency_type: str


@router.get("/services", response_model=list[ServiceOut])
async def list_services(
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> list[ServiceOut]:
    res = await db.execute(
        select(Service)
        .where(Service.organization_id == tenant.organization_id)
        .order_by(Service.name.asc())
    )
    return [ServiceOut.model_validate(s) for s in res.scalars().all()]


@router.post("/services", response_model=ServiceOut, status_code=status.HTTP_201_CREATED)
async def create_service(
    payload: ServiceCreate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> ServiceOut:
    existing = await db.execute(
        select(Service).where(
            Service.organization_id == tenant.organization_id,
            Service.slug == payload.slug,
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise ConflictError(f"Service '{payload.slug}' already exists")
    if payload.owner_team_id is not None:
        owner_team = (
            await db.execute(
                select(Team.id).where(
                    Team.id == payload.owner_team_id,
                    Team.organization_id == tenant.organization_id,
                )
            )
        ).scalar_one_or_none()
        if owner_team is None:
            raise NotFoundError("Owner team not found in organization")
    if payload.escalation_policy_id is not None:
        policy = (
            await db.execute(
                select(EscalationPolicy.id).where(
                    EscalationPolicy.id == payload.escalation_policy_id,
                    EscalationPolicy.organization_id == tenant.organization_id,
                )
            )
        ).scalar_one_or_none()
        if policy is None:
            raise NotFoundError("Escalation policy not found in organization")

    service = Service(
        organization_id=tenant.organization_id,
        slug=payload.slug,
        name=payload.name.strip(),
        description=payload.description,
        owner_team_id=payload.owner_team_id,
        escalation_policy_id=payload.escalation_policy_id,
        default_severity=payload.default_severity,
    )
    db.add(service)
    await db.flush()
    await record_audit_log(
        db,
        organization_id=tenant.organization_id,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
        action="service.created",
        resource_type="service",
        resource_id=str(service.id),
        changes={"slug": service.slug},
    )
    await db.commit()
    await db.refresh(service)
    return ServiceOut.model_validate(service)


@router.get("/teams", response_model=list[TeamOut])
async def list_teams(
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> list[TeamOut]:
    res = await db.execute(
        select(Team)
        .where(Team.organization_id == tenant.organization_id)
        .order_by(Team.name.asc())
    )
    return [TeamOut.model_validate(t) for t in res.scalars().all()]


@router.post("/teams", response_model=TeamOut, status_code=status.HTTP_201_CREATED)
async def create_team(
    payload: TeamCreate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> TeamOut:
    clean_name = payload.name.strip()
    existing = await db.execute(
        select(Team).where(
            Team.organization_id == tenant.organization_id,
            (Team.slug == payload.slug) | (Team.name == clean_name),
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise ConflictError(f"Team '{payload.slug}' or name '{clean_name}' already exists")
    team = Team(
        organization_id=tenant.organization_id,
        name=clean_name,
        slug=payload.slug,
        description=payload.description,
    )
    db.add(team)
    await db.flush()
    await record_audit_log(
        db,
        organization_id=tenant.organization_id,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
        action="team.created",
        resource_type="team",
        resource_id=str(team.id),
    )
    await db.commit()
    await db.refresh(team)
    return TeamOut.model_validate(team)


@router.get("/services/dependencies", response_model=list[ServiceDependencyOut])
async def list_service_dependencies(
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> list[ServiceDependencyOut]:
    res = await db.execute(
        select(ServiceDependency).where(
            ServiceDependency.organization_id == tenant.organization_id
        )
    )
    return [
        ServiceDependencyOut(
            id=str(dep.id),
            service_id=str(dep.service_id),
            depends_on_service_id=str(dep.depends_on_service_id),
            dependency_type=dep.dependency_type,
        )
        for dep in res.scalars().all()
    ]


@router.post(
    "/services/dependencies",
    response_model=ServiceDependencyOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_service_dependency(
    payload: ServiceDependencyCreate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> ServiceDependencyOut:
    import uuid

    try:
        src_id = uuid.UUID(payload.service_id)
        dst_id = uuid.UUID(payload.depends_on_service_id)
    except ValueError as exc:
        raise AppError("Invalid service UUID format") from exc
    if src_id == dst_id:
        raise ConflictError("A service cannot depend on itself")

    src = (
        await db.execute(
            select(Service.id).where(
                Service.id == src_id,
                Service.organization_id == tenant.organization_id,
            )
        )
    ).scalar_one_or_none()
    dst = (
        await db.execute(
            select(Service.id).where(
                Service.id == dst_id,
                Service.organization_id == tenant.organization_id,
            )
        )
    ).scalar_one_or_none()
    if src is None or dst is None:
        raise NotFoundError("Referenced service not found")

    existing = (
        await db.execute(
            select(ServiceDependency)
            .where(ServiceDependency.organization_id == tenant.organization_id)
            .where(ServiceDependency.service_id == src_id)
            .where(ServiceDependency.depends_on_service_id == dst_id)
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError("Service dependency edge already exists")

    dep = ServiceDependency(
        organization_id=tenant.organization_id,
        service_id=src_id,
        depends_on_service_id=dst_id,
        dependency_type=payload.dependency_type,
    )
    db.add(dep)
    await db.flush()
    await record_audit_log(
        db,
        organization_id=tenant.organization_id,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
        action="service_dependency.created",
        resource_type="service_dependency",
        resource_id=str(dep.id),
    )
    await db.commit()
    return ServiceDependencyOut(
        id=str(dep.id),
        service_id=str(dep.service_id),
        depends_on_service_id=str(dep.depends_on_service_id),
        dependency_type=dep.dependency_type,
    )


@router.delete(
    "/services/dependencies/{dependency_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_service_dependency_route(
    dependency_id: uuid.UUID,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> None:
    await delete_service_dependency_record(
        db,
        organization_id=tenant.organization_id,
        dependency_id=dependency_id,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )


@router.patch("/services/{service_id}", response_model=ServiceOut)
async def update_service_route(
    service_id: uuid.UUID,
    payload: ServiceUpdate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> ServiceOut:
    service = await update_service_record(
        db,
        organization_id=tenant.organization_id,
        service_id=service_id,
        payload=payload,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )
    return ServiceOut.model_validate(service)


@router.delete("/services/{service_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_service_route(
    service_id: uuid.UUID,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> None:
    await delete_service_record(
        db,
        organization_id=tenant.organization_id,
        service_id=service_id,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )


@router.patch("/teams/{team_id}", response_model=TeamOut)
async def update_team_route(
    team_id: uuid.UUID,
    payload: TeamUpdate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> TeamOut:
    team = await update_team_record(
        db,
        organization_id=tenant.organization_id,
        team_id=team_id,
        payload=payload,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )
    return TeamOut.model_validate(team)


@router.delete("/teams/{team_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_team_route(
    team_id: uuid.UUID,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> None:
    await delete_team_record(
        db,
        organization_id=tenant.organization_id,
        team_id=team_id,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )


@router.get("/teams/{team_id}/members", response_model=list[TeamMemberOut])
async def list_team_members_route(
    team_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> list[TeamMemberOut]:
    return await list_team_members(
        db,
        organization_id=tenant.organization_id,
        team_id=team_id,
    )


@router.post(
    "/teams/{team_id}/members",
    response_model=TeamMemberOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_team_member_route(
    team_id: uuid.UUID,
    payload: TeamMemberAddRequest,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> TeamMemberOut:
    return await add_team_member(
        db,
        organization_id=tenant.organization_id,
        team_id=team_id,
        payload=payload,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )


@router.delete(
    "/teams/{team_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_team_member_route(
    team_id: uuid.UUID,
    user_id: uuid.UUID,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> None:
    await remove_team_member(
        db,
        organization_id=tenant.organization_id,
        team_id=team_id,
        user_id=user_id,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )


@router.get("/escalation-policies", response_model=list[EscalationPolicyOut])
async def list_escalation_policies_route(
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> list[EscalationPolicyOut]:
    policies = await list_escalation_policies(db, organization_id=tenant.organization_id)
    return [EscalationPolicyOut.model_validate(p) for p in policies]


@router.post(
    "/escalation-policies",
    response_model=EscalationPolicyOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_escalation_policy_route(
    payload: EscalationPolicyCreate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> EscalationPolicyOut:
    policy = await create_escalation_policy(
        db,
        organization_id=tenant.organization_id,
        payload=payload,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )
    return EscalationPolicyOut.model_validate(policy)


@router.patch("/escalation-policies/{policy_id}", response_model=EscalationPolicyOut)
async def update_escalation_policy_route(
    policy_id: uuid.UUID,
    payload: EscalationPolicyUpdate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> EscalationPolicyOut:
    policy = await update_escalation_policy(
        db,
        organization_id=tenant.organization_id,
        policy_id=policy_id,
        payload=payload,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )
    return EscalationPolicyOut.model_validate(policy)


@router.delete("/escalation-policies/{policy_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_escalation_policy_route(
    policy_id: uuid.UUID,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> None:
    await delete_escalation_policy(
        db,
        organization_id=tenant.organization_id,
        policy_id=policy_id,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )
