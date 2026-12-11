"""Organization-scoped endpoints for user management and webhook API keys."""

import uuid

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantContext, get_client_ip, require_tenant_roles
from app.core.ws_manager import ws_manager
from app.db.session import get_db
from app.schemas.auth import (
    ApiKeyCreate,
    ApiKeyCreatedOut,
    ApiKeyOut,
    UserCreate,
    UserOut,
    UserUpdate,
)
from app.services.auth_service import (
    create_api_key,
    create_user,
    list_api_keys,
    list_organization_users,
    revoke_api_key,
    update_user,
)

router = APIRouter(tags=["admin"])


@router.get("/users", response_model=list[UserOut])
async def list_users(
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> list[UserOut]:
    return await list_organization_users(db, tenant.organization_id)


@router.post("/users", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user_route(
    payload: UserCreate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    return await create_user(
        db,
        payload,
        tenant.user.id,
        get_client_ip(request),
        organization_id=tenant.organization_id,
    )


@router.patch("/users/{user_id}", response_model=UserOut)
async def update_user_route(
    user_id: uuid.UUID,
    payload: UserUpdate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    updated = await update_user(
        db,
        user_id,
        payload,
        tenant.user.id,
        get_client_ip(request),
        organization_id=tenant.organization_id,
    )
    if payload.is_active is False or payload.role is not None or payload.password is not None:
        await ws_manager.disconnect_user(
            user_id, reason="Account permissions or credentials updated"
        )
    return updated


@router.get("/api-keys", response_model=list[ApiKeyOut])
async def get_api_keys(
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> list[ApiKeyOut]:
    return await list_api_keys(db, organization_id=tenant.organization_id)


@router.post("/api-keys", response_model=ApiKeyCreatedOut, status_code=status.HTTP_201_CREATED)
async def create_api_key_route(
    payload: ApiKeyCreate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> ApiKeyCreatedOut:
    return await create_api_key(
        db,
        name=payload.name,
        scopes=payload.scopes,
        enable_hmac=payload.enable_hmac,
        expires_at=payload.expires_at,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
        organization_id=tenant.organization_id,
    )


@router.delete("/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key_route(
    key_id: uuid.UUID,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> None:
    await revoke_api_key(
        db,
        key_id,
        tenant.user.id,
        get_client_ip(request),
        organization_id=tenant.organization_id,
    )
