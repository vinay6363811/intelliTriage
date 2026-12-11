"""Alert silence rule endpoints."""

import uuid

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_client_ip, get_current_user, require_roles
from app.db.session import get_db
from app.models.user import User
from app.schemas.alert import SilenceCreate, SilenceOut
from app.services.silence_service import create_silence, expire_silence, list_silences

router = APIRouter(prefix="/silences", tags=["silences"])


@router.get("", response_model=list[SilenceOut])
async def get_silences(
    include_expired: bool = Query(default=False),
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[SilenceOut]:
    rules = await list_silences(db, include_expired=include_expired)
    return [SilenceOut.model_validate(r) for r in rules]


@router.post("", response_model=SilenceOut, status_code=status.HTTP_201_CREATED)
async def create_silence_route(
    payload: SilenceCreate,
    request: Request,
    actor: User = Depends(require_roles("admin", "responder")),
    db: AsyncSession = Depends(get_db),
) -> SilenceOut:
    rule = await create_silence(db, payload, actor.id, get_client_ip(request))
    return SilenceOut.model_validate(rule)


@router.delete("/{silence_id}", response_model=SilenceOut)
async def expire_silence_route(
    silence_id: uuid.UUID,
    request: Request,
    actor: User = Depends(require_roles("admin", "responder")),
    db: AsyncSession = Depends(get_db),
) -> SilenceOut:
    rule = await expire_silence(db, silence_id, actor.id, get_client_ip(request))
    return SilenceOut.model_validate(rule)
