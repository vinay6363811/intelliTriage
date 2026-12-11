"""Authentication endpoints: login, refresh cookie rotation, logout, me, ws-ticket."""

from urllib.parse import urlparse

from fastapi import APIRouter, Cookie, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_client_ip, get_current_user
from app.core.config import get_settings
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.rate_limit import rate_limiter
from app.core.ws_manager import ws_manager
from app.db.session import get_db
from app.models.user import User
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    TokenResponse,
    UserOut,
    WSTicketResponse,
)
from app.services.audit_service import record_audit_log
from app.services.auth_service import (
    authenticate_user,
    change_own_password,
    revoke_refresh_token,
    rotate_refresh_token,
)

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE_NAME = "intellitriage_refresh"


def _set_refresh_cookie(response: Response, raw_token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        secure=settings.is_production,
        samesite="lax",
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        path=f"{settings.API_V1_PREFIX}/auth",
    )


def _verify_origin(request: Request) -> None:
    """CSRF guard on cookie-authenticated endpoints using Origin and Referer fallback."""
    settings = get_settings()
    allowed = {o.rstrip("/") for o in settings.CORS_ORIGINS}

    origin = request.headers.get("Origin")
    if origin:
        if origin.rstrip("/") not in allowed:
            raise ForbiddenError("Untrusted request origin")
        return

    referer = request.headers.get("Referer")
    if referer:
        parsed = urlparse(referer)
        if parsed.scheme and parsed.netloc:
            ref_origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
            if ref_origin not in allowed:
                raise ForbiddenError("Untrusted request referer origin")


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    client_ip = get_client_ip(request)
    await rate_limiter.check(f"login_ip:{client_ip or 'unknown'}", limit=15, window_seconds=60)
    await rate_limiter.check(
        f"login_email:{payload.email.strip().lower()}",
        limit=10,
        window_seconds=60,
    )

    user, access_token, raw_refresh = await authenticate_user(
        db,
        email=payload.email,
        password=payload.password,
        device_info=payload.device_info or request.headers.get("User-Agent", "")[:250],
        ip_address=client_ip,
    )
    _set_refresh_cookie(response, raw_refresh)
    settings = get_settings()
    return TokenResponse(
        access_token=access_token,
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        user=UserOut.model_validate(user),
    )


@router.post("/refresh", response_model=TokenResponse)
async def refresh_session(
    request: Request,
    response: Response,
    refresh_cookie: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    _verify_origin(request)
    client_ip = get_client_ip(request)
    await rate_limiter.check(f"refresh:{client_ip or 'unknown'}", limit=30, window_seconds=60)
    if not refresh_cookie:
        raise UnauthorizedError("Missing refresh cookie")

    user, access_token, next_refresh = await rotate_refresh_token(
        db,
        raw_refresh_token=refresh_cookie,
        ip_address=client_ip,
    )
    _set_refresh_cookie(response, next_refresh)
    settings = get_settings()
    return TokenResponse(
        access_token=access_token,
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        user=UserOut.model_validate(user),
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    refresh_cookie: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    db: AsyncSession = Depends(get_db),
) -> None:
    _verify_origin(request)
    revoked_user_id = await revoke_refresh_token(db, raw_refresh_token=refresh_cookie)
    if revoked_user_id is not None:
        await record_audit_log(
            db,
            actor_user_id=revoked_user_id,
            actor_ip=get_client_ip(request),
            action="auth.logout",
            resource_type="user",
            resource_id=str(revoked_user_id),
        )
        await db.commit()
    settings = get_settings()
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=f"{settings.API_V1_PREFIX}/auth",
    )


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password_route(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    await change_own_password(
        db,
        user=user,
        current_password=payload.current_password,
        new_password=payload.new_password,
        actor_ip=get_client_ip(request),
    )
    settings = get_settings()
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=f"{settings.API_V1_PREFIX}/auth",
    )
    await ws_manager.disconnect_user(user.id, reason="Password changed")


@router.get("/me", response_model=UserOut)
async def get_me(user: User = Depends(get_current_user)) -> UserOut:
    return UserOut.model_validate(user)


@router.post("/ws-ticket", response_model=WSTicketResponse)
async def create_ws_ticket(user: User = Depends(get_current_user)) -> WSTicketResponse:
    await rate_limiter.check(f"ws_ticket:{user.id}", limit=30, window_seconds=60)
    ticket, ttl = await ws_manager.issue_ticket(user.id, user.role)
    return WSTicketResponse(ticket=ticket, expires_in=ttl)
