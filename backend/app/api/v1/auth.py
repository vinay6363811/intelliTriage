"""Authentication, company registration, verification, and password reset endpoints."""

import uuid
from urllib.parse import urlparse

from fastapi import APIRouter, Cookie, Depends, Request, Response, status
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    TenantContext,
    get_client_ip,
    get_optional_current_user,
    get_tenant_context,
)
from app.core.config import get_settings
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.rate_limit import rate_limiter
from app.core.security import decode_access_token, hash_token, to_legacy_user_role
from app.core.ws_manager import ws_manager
from app.db.session import get_db
from app.models.organization import LEGACY_ORG_ID, Organization
from app.models.user import User
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    TokenResponse,
    UserOut,
    WSTicketResponse,
)
from app.schemas.organization import (
    CompanyRegisterRequest,
    CompanyRegisterResponse,
    GenericAcceptedResponse,
    OrganizationSummaryOut,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    ResendVerificationRequest,
    VerifyEmailRequest,
    VerifyEmailResponse,
)
from app.schemas.team import (
    InvitationAcceptRequest,
    InvitationAcceptResponse,
    InvitationPreviewRequest,
    InvitationPreviewResponse,
    SwitchOrganizationRequest,
)
from app.services.audit_service import record_audit_log
from app.services.auth_service import (
    authenticate_user,
    change_own_password,
    revoke_refresh_session,
    rotate_refresh_token,
)
from app.services.onboarding_service import (
    confirm_password_reset,
    register_company,
    request_password_reset,
    resend_company_verification,
    serialize_org_summary,
    verify_company_email,
)
from app.services.team_service import (
    accept_organization_invitation,
    list_user_organizations,
    preview_organization_invitation,
    switch_user_organization,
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
        samesite=settings.COOKIE_SAMESITE,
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


async def _build_user_and_org(
    db: AsyncSession,
    *,
    user: User,
    access_token: str,
) -> tuple[UserOut, OrganizationSummaryOut | None]:
    claims = decode_access_token(access_token)
    org_summary: OrganizationSummaryOut | None = None
    insp = sa_inspect(user, raiseerr=False)
    is_persisted = bool(insp is not None and insp.persistent)
    if claims and is_persisted and claims.get("org_id") is not None:
        try:
            org_id = uuid.UUID(str(claims["org_id"]))
        except ValueError:
            org_id = None
        if org_id is not None:
            org = (
                await db.execute(select(Organization).where(Organization.id == org_id))
            ).scalar_one_or_none()
            if isinstance(org, Organization):
                role_claim = claims.get("org_role")
                org_summary = serialize_org_summary(
                    org,
                    role=str(role_claim) if role_claim is not None else None,
                )
    user_updates: dict[str, object] = {"organization": org_summary}
    if org_summary is not None and org_summary.my_role is not None:
        user_updates["role"] = to_legacy_user_role(org_summary.my_role)
    user_out = UserOut.model_validate(user).model_copy(update=user_updates)
    return user_out, org_summary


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
    user_out, org_summary = await _build_user_and_org(
        db, user=user, access_token=access_token
    )
    return TokenResponse(
        access_token=access_token,
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        user=user_out,
        organization=org_summary,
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
    user_out, org_summary = await _build_user_and_org(
        db, user=user, access_token=access_token
    )
    return TokenResponse(
        access_token=access_token,
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        user=user_out,
        organization=org_summary,
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    refresh_cookie: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    db: AsyncSession = Depends(get_db),
) -> None:
    _verify_origin(request)
    revoked_user_id, revoked_org_id = await revoke_refresh_session(
        db, raw_refresh_token=refresh_cookie
    )
    if revoked_user_id is not None:
        await record_audit_log(
            db,
            actor_user_id=revoked_user_id,
            actor_ip=get_client_ip(request),
            action="auth.logout",
            resource_type="user",
            resource_id=str(revoked_user_id),
            organization_id=revoked_org_id or LEGACY_ORG_ID,
        )
        await db.commit()
    settings = get_settings()
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=f"{settings.API_V1_PREFIX}/auth",
        httponly=True,
        secure=settings.is_production,
        samesite=settings.COOKIE_SAMESITE,
    )


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password_route(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> None:
    await change_own_password(
        db,
        user=tenant.user,
        current_password=payload.current_password,
        new_password=payload.new_password,
        actor_ip=get_client_ip(request),
        organization_id=tenant.organization_id,
    )
    settings = get_settings()
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=f"{settings.API_V1_PREFIX}/auth",
        httponly=True,
        secure=settings.is_production,
        samesite=settings.COOKIE_SAMESITE,
    )
    await ws_manager.disconnect_user(tenant.user.id, reason="Password changed")


@router.get("/me", response_model=UserOut)
async def get_me(tenant: TenantContext = Depends(get_tenant_context)) -> UserOut:
    org_summary = (
        serialize_org_summary(tenant.organization, role=tenant.role)
        if tenant.organization is not None
        else None
    )
    user_updates: dict[str, object] = {"organization": org_summary}
    if tenant.role:
        user_updates["role"] = to_legacy_user_role(tenant.role)
    return UserOut.model_validate(tenant.user).model_copy(update=user_updates)


@router.post("/ws-ticket", response_model=WSTicketResponse)
async def create_ws_ticket(tenant: TenantContext = Depends(get_tenant_context)) -> WSTicketResponse:
    await rate_limiter.check(f"ws_ticket:{tenant.user.id}", limit=30, window_seconds=60)
    ticket, ttl = await ws_manager.issue_ticket(
        tenant.user.id,
        tenant.role,
        organization_id=tenant.organization_id,
    )
    return WSTicketResponse(ticket=ticket, expires_in=ttl)


@router.post(
    "/register-company",
    response_model=CompanyRegisterResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def register_company_route(
    payload: CompanyRegisterRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> CompanyRegisterResponse:
    """Self-service company registration requiring email verification before activation."""
    client_ip = get_client_ip(request)
    await rate_limiter.check(
        f"register_ip:{client_ip or 'unknown'}", limit=10, window_seconds=900
    )
    await rate_limiter.check(
        f"register_email:{payload.official_email.strip().lower()}",
        limit=5,
        window_seconds=900,
    )
    return await register_company(db, payload=payload, actor_ip=client_ip)


@router.post("/verify-email", response_model=VerifyEmailResponse)
async def verify_email_route(
    payload: VerifyEmailRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> VerifyEmailResponse:
    """Verify email token and provision Organization + first org_admin User & membership."""
    client_ip = get_client_ip(request)
    await rate_limiter.check(
        f"verify_email_ip:{client_ip or 'unknown'}", limit=15, window_seconds=300
    )
    await rate_limiter.check(
        f"verify_email_tok:{hash_token(payload.token.strip())[:16]}",
        limit=8,
        window_seconds=300,
    )
    return await verify_company_email(db, raw_token=payload.token, actor_ip=client_ip)


@router.post(
    "/verify-email/resend",
    response_model=GenericAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def resend_verification_route(
    payload: ResendVerificationRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> GenericAcceptedResponse:
    """Resend verification instructions for pending registrations (anti-enumeration)."""
    client_ip = get_client_ip(request)
    await rate_limiter.check(
        f"resend_verif_ip:{client_ip or 'unknown'}", limit=10, window_seconds=900
    )
    await rate_limiter.check(
        f"resend_verif_email:{payload.official_email.strip().lower()}",
        limit=4,
        window_seconds=900,
    )
    return await resend_company_verification(
        db,
        official_email=payload.official_email,
        actor_ip=client_ip,
    )


@router.post(
    "/password-reset/request",
    response_model=GenericAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def request_password_reset_route(
    payload: PasswordResetRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> GenericAcceptedResponse:
    """Trigger password reset instructions without disclosing whether the email exists."""
    client_ip = get_client_ip(request)
    await rate_limiter.check(
        f"pwd_reset_req_ip:{client_ip or 'unknown'}", limit=10, window_seconds=900
    )
    await rate_limiter.check(
        f"pwd_reset_req_email:{payload.email.strip().lower()}",
        limit=5,
        window_seconds=900,
    )
    response_body, _raw_token = await request_password_reset(
        db,
        email=payload.email,
        actor_ip=client_ip,
    )
    return response_body


@router.post("/password-reset/confirm", status_code=status.HTTP_204_NO_CONTENT)
async def confirm_password_reset_route(
    payload: PasswordResetConfirmRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> None:
    """Verify single-use password reset token, update password, and revoke active sessions."""
    client_ip = get_client_ip(request)
    await rate_limiter.check(
        f"pwd_reset_confirm_ip:{client_ip or 'unknown'}", limit=10, window_seconds=900
    )
    user_id = await confirm_password_reset(
        db,
        raw_token=payload.token,
        new_password=payload.new_password,
        actor_ip=client_ip,
    )
    settings = get_settings()
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=f"{settings.API_V1_PREFIX}/auth",
        httponly=True,
        secure=settings.is_production,
        samesite=settings.COOKIE_SAMESITE,
    )
    await ws_manager.disconnect_user(user_id, reason="Password reset completed")


@router.post("/invitations/preview", response_model=InvitationPreviewResponse)
async def preview_invitation_route(
    payload: InvitationPreviewRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> InvitationPreviewResponse:
    """Validate an organization invitation token before acceptance."""
    client_ip = get_client_ip(request)
    await rate_limiter.check(
        f"invite_preview_ip:{client_ip or 'unknown'}", limit=20, window_seconds=300
    )
    await rate_limiter.check(
        f"invite_preview_tok:{hash_token(payload.token.strip())[:16]}",
        limit=10,
        window_seconds=300,
    )
    return await preview_organization_invitation(db, raw_token=payload.token)


@router.post("/invitations/accept", response_model=InvitationAcceptResponse)
async def accept_invitation_route(
    payload: InvitationAcceptRequest,
    request: Request,
    current_user: User | None = Depends(get_optional_current_user),
    db: AsyncSession = Depends(get_db),
) -> InvitationAcceptResponse:
    """Accept a single-use organization invitation (new signup or existing user verification)."""
    client_ip = get_client_ip(request)
    await rate_limiter.check(
        f"invite_accept_ip:{client_ip or 'unknown'}", limit=15, window_seconds=300
    )
    await rate_limiter.check(
        f"invite_accept_tok:{hash_token(payload.token.strip())[:16]}",
        limit=8,
        window_seconds=300,
    )
    return await accept_organization_invitation(
        db,
        raw_token=payload.token,
        full_name=payload.full_name,
        password=payload.password,
        authenticated_user=current_user,
        actor_ip=client_ip,
    )


@router.get("/organizations", response_model=list[OrganizationSummaryOut])
async def list_my_organizations_route(
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> list[OrganizationSummaryOut]:
    """List active organization memberships for the authenticated user."""
    return await list_user_organizations(db, user_id=tenant.user.id)


@router.post("/switch-organization", response_model=TokenResponse)
async def switch_organization_route(
    payload: SwitchOrganizationRequest,
    request: Request,
    response: Response,
    refresh_cookie: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """Switch active workspace after server-side membership check and issue org-bound tokens."""
    _verify_origin(request)
    client_ip = get_client_ip(request)
    await rate_limiter.check(f"switch_org:{tenant.user.id}", limit=30, window_seconds=60)
    user, access_token, next_refresh, org_summary = await switch_user_organization(
        db,
        user_id=tenant.user.id,
        target_organization_id=payload.organization_id,
        device_info=request.headers.get("User-Agent", "")[:250],
        ip_address=client_ip,
        previous_refresh_token=refresh_cookie,
    )
    _set_refresh_cookie(response, next_refresh)
    settings = get_settings()
    user_out = UserOut.model_validate(user).model_copy(
        update={
            "role": to_legacy_user_role(org_summary.my_role),
            "organization": org_summary,
        }
    )
    return TokenResponse(
        access_token=access_token,
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        user=user_out,
        organization=org_summary,
    )
