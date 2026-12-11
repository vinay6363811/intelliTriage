"""Service catalog and on-call team endpoints."""

from typing import Literal

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_client_ip, get_current_user, require_roles
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.db.session import get_db
from app.models.service import Service, ServiceDependency
from app.models.user import Team, User
from app.schemas.rules import ServiceCreate, ServiceOut, TeamCreate, TeamOut
from app.services.audit_service import record_audit_log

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
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ServiceOut]:
    res = await db.execute(select(Service).order_by(Service.name.asc()))
    return [ServiceOut.model_validate(s) for s in res.scalars().all()]


@router.post("/services", response_model=ServiceOut, status_code=status.HTTP_201_CREATED)
async def create_service(
    payload: ServiceCreate,
    request: Request,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> ServiceOut:
    existing = await db.execute(select(Service).where(Service.slug == payload.slug))
    if existing.scalar_one_or_none() is not None:
        raise ConflictError(f"Service '{payload.slug}' already exists")
    service = Service(
        slug=payload.slug,
        name=payload.name.strip(),
        description=payload.description,
        owner_team_id=payload.owner_team_id,
        default_severity=payload.default_severity,
    )
    db.add(service)
    await db.flush()
    await record_audit_log(
        db,
        actor_user_id=actor.id,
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
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[TeamOut]:
    res = await db.execute(select(Team).order_by(Team.name.asc()))
    return [TeamOut.model_validate(t) for t in res.scalars().all()]


@router.post("/teams", response_model=TeamOut, status_code=status.HTTP_201_CREATED)
async def create_team(
    payload: TeamCreate,
    request: Request,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> TeamOut:
    existing = await db.execute(select(Team).where(Team.slug == payload.slug))
    if existing.scalar_one_or_none() is not None:
        raise ConflictError(f"Team '{payload.slug}' already exists")
    team = Team(name=payload.name.strip(), slug=payload.slug, description=payload.description)
    db.add(team)
    await db.flush()
    await record_audit_log(
        db,
        actor_user_id=actor.id,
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
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ServiceDependencyOut]:
    res = await db.execute(select(ServiceDependency))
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
    actor: User = Depends(require_roles("admin")),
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

    src = (await db.execute(select(Service.id).where(Service.id == src_id))).scalar_one_or_none()
    dst = (await db.execute(select(Service.id).where(Service.id == dst_id))).scalar_one_or_none()
    if src is None or dst is None:
        raise NotFoundError("Referenced service not found")

    existing = (
        await db.execute(
            select(ServiceDependency)
            .where(ServiceDependency.service_id == src_id)
            .where(ServiceDependency.depends_on_service_id == dst_id)
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError("Service dependency edge already exists")

    dep = ServiceDependency(
        service_id=src_id,
        depends_on_service_id=dst_id,
        dependency_type=payload.dependency_type,
    )
    db.add(dep)
    await db.flush()
    await record_audit_log(
        db,
        actor_user_id=actor.id,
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
