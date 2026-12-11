"""Alert silence rule endpoints."""

import uuid

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantContext, get_client_ip, get_tenant_context, require_tenant_roles
from app.db.session import get_db
from app.schemas.alert import SilenceCreate, SilenceOut
from app.services.silence_service import create_silence, expire_silence, list_silences

router = APIRouter(prefix="/silences", tags=["silences"])


@router.get("", response_model=list[SilenceOut])
async def get_silences(
    include_expired: bool = Query(default=False),
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> list[SilenceOut]:
    rules = await list_silences(
        db,
        include_expired=include_expired,
        organization_id=tenant.organization_id,
    )
    return [SilenceOut.model_validate(r) for r in rules]


@router.post("", response_model=SilenceOut, status_code=status.HTTP_201_CREATED)
async def create_silence_route(
    payload: SilenceCreate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> SilenceOut:
    rule = await create_silence(
        db,
        payload,
        tenant.user.id,
        get_client_ip(request),
        organization_id=tenant.organization_id,
    )
    return SilenceOut.model_validate(rule)


@router.delete("/{silence_id}", response_model=SilenceOut)
async def expire_silence_route(
    silence_id: uuid.UUID,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> SilenceOut:
    rule = await expire_silence(
        db,
        silence_id,
        tenant.user.id,
        get_client_ip(request),
        organization_id=tenant.organization_id,
    )
    return SilenceOut.model_validate(rule)
