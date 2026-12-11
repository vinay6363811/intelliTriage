"""Admin endpoints for user management and scoped webhook API keys."""

import uuid

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_client_ip, require_roles
from app.core.ws_manager import ws_manager
from app.db.session import get_db
from app.models.user import User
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
    revoke_api_key,
    update_user,
)

router = APIRouter(tags=["admin"])


@router.get("/users", response_model=list[UserOut])
async def list_users(
    _user: User = Depends(require_roles("admin", "responder")),
    db: AsyncSession = Depends(get_db),
) -> list[UserOut]:
    res = await db.execute(select(User).order_by(User.full_name.asc()))
    return [UserOut.model_validate(u) for u in res.scalars().all()]


@router.post("/users", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user_route(
    payload: UserCreate,
    request: Request,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    return await create_user(db, payload, actor.id, get_client_ip(request))


@router.patch("/users/{user_id}", response_model=UserOut)
async def update_user_route(
    user_id: uuid.UUID,
    payload: UserUpdate,
    request: Request,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    updated = await update_user(db, user_id, payload, actor.id, get_client_ip(request))
    if payload.is_active is False or payload.role is not None or payload.password is not None:
        await ws_manager.disconnect_user(
            user_id, reason="Account permissions or credentials updated"
        )
    return updated


@router.get("/api-keys", response_model=list[ApiKeyOut])
async def get_api_keys(
    _actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> list[ApiKeyOut]:
    return await list_api_keys(db)


@router.post("/api-keys", response_model=ApiKeyCreatedOut, status_code=status.HTTP_201_CREATED)
async def create_api_key_route(
    payload: ApiKeyCreate,
    request: Request,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> ApiKeyCreatedOut:
    return await create_api_key(
        db,
        name=payload.name,
        scopes=payload.scopes,
        enable_hmac=payload.enable_hmac,
        expires_at=payload.expires_at,
        actor_user_id=actor.id,
        actor_ip=get_client_ip(request),
    )


@router.delete("/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key_route(
    key_id: uuid.UUID,
    request: Request,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> None:
    await revoke_api_key(db, key_id, actor.id, get_client_ip(request))
