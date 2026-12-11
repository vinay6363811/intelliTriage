"""Self-service company registration, email verification, password reset & onboarding."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

import structlog
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
    UnauthorizedError,
)
from app.core.security import (
    generate_api_key,
    generate_opaque_token,
    hash_password,
    hash_token,
    normalize_org_role,
)
from app.models.notification import ApiKey
from app.models.organization import (
    LEGACY_ORG_ID,
    CompanyRegistration,
    Organization,
    OrganizationMembership,
    PasswordResetToken,
)
from app.models.service import Service
from app.models.user import RefreshToken, Team, TeamMember, User
from app.schemas.organization import (
    CompanyRegisterRequest,
    CompanyRegisterResponse,
    GenericAcceptedResponse,
    OnboardingCompleteRequest,
    OnboardingCompleteResponse,
    OrganizationOut,
    OrganizationProfileUpdate,
    OrganizationSettingsUpdate,
    OrganizationSummaryOut,
    VerifyEmailResponse,
    slugify_company_name,
)
from app.services.audit_service import record_audit_log
from app.services.email_service import (
    send_company_verification_email,
    send_password_reset_email,
)

logger = structlog.get_logger(__name__)

_DEFAULT_ORG_SETTINGS: dict[str, object] = {
    "correlation_window_seconds": 1800,
    "auto_resolve_grace_seconds": 60,
    "alert_retention_days": 30,
    "slack_notifications_enabled": True,
    "webpush_enabled": True,
}


async def _acquire_pg_lock(db: AsyncSession, key: str) -> None:
    """Acquire transaction-scoped PostgreSQL advisory lock when backed by PostgreSQL."""
    try:
        bind = db.get_bind()
    except Exception:
        bind = None
    if bind is not None and getattr(bind.dialect, "name", "") == "postgresql":
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))").bindparams(lock_key=key)
        )


def serialize_org_summary(
    org: Organization,
    *,
    role: str | None = None,
) -> OrganizationSummaryOut:
    return OrganizationSummaryOut(
        id=org.id,
        name=org.name,
        slug=org.slug,
        status=org.status,
        is_default=org.is_default,
        onboarding_completed=org.onboarding_completed,
        my_role=role,
    )


def serialize_organization(
    org: Organization,
    *,
    role: str | None = None,
) -> OrganizationOut:
    merged_settings = {**_DEFAULT_ORG_SETTINGS, **(org.settings or {})}
    return OrganizationOut(
        id=org.id,
        name=org.name,
        slug=org.slug,
        status=org.status,
        is_default=org.is_default,
        onboarding_completed=org.onboarding_completed,
        my_role=role,
        profile=dict(org.profile or {}),
        settings=merged_settings,
        created_at=org.created_at,
        updated_at=org.updated_at,
    )


async def register_company(
    db: AsyncSession,
    *,
    payload: CompanyRegisterRequest,
    actor_ip: str | None,
) -> CompanyRegisterResponse:
    """Register a pending company workspace requiring email verification before activation."""
    settings = get_settings()
    if settings.is_production and not settings.email_configured:
        raise ServiceUnavailableError(
            "Email verification provider is not configured on this server"
        )

    clean_name = payload.company_name.strip()
    clean_slug = payload.company_slug or slugify_company_name(clean_name)
    if not clean_slug or len(clean_slug) < 2:
        raise AppError("Company name must include at least 2 alphanumeric characters")

    clean_email = payload.official_email.strip().lower()
    now = datetime.now(UTC)

    await _acquire_pg_lock(db, f"company_reg_slug:{clean_slug}")
    await _acquire_pg_lock(db, f"company_reg_email:{clean_email}")

    # Reject duplicate organization name or workspace slug (does not leak user email existence)
    existing_org = (
        await db.execute(
            select(Organization.id).where(
                (Organization.slug == clean_slug)
                | (func.lower(Organization.name) == clean_name.lower())
            )
        )
    ).scalar_one_or_none()
    if existing_org is not None:
        raise ConflictError("A company workspace with this name or identifier already exists")

    claimed_pending = (
        await db.execute(
            select(CompanyRegistration.id)
            .where(CompanyRegistration.company_slug == clean_slug)
            .where(CompanyRegistration.status == "pending")
            .where(CompanyRegistration.expires_at > now)
            .where(CompanyRegistration.official_email != clean_email)
        )
    ).scalar_one_or_none()
    if claimed_pending is not None:
        raise ConflictError(
            "A company registration with this workspace identifier is already pending"
        )

    # Anti-email-enumeration: if email already belongs to a User, do NOT expose existence or tokens
    existing_user = (
        await db.execute(select(User.id).where(User.email == clean_email))
    ).scalar_one_or_none()
    pw_hash = hash_password(payload.password)
    if existing_user is not None:
        await record_audit_log(
            db,
            actor_user_id=None,
            actor_ip=actor_ip,
            action="company.registration_suppressed_existing_email",
            resource_type="company_registration",
            resource_id=clean_slug,
            organization_id=LEGACY_ORG_ID,
        )
        await db.commit()
        return CompanyRegisterResponse(
            accepted=True,
            requires_verification=True,
            email_sent=settings.email_configured,
            delivery_mode="smtp" if settings.email_configured else "not_configured",
            message=(
                "Registration request submitted. If the account is eligible, check your "
                "email or contact your workspace administrator."
            ),
            company_slug=None,
            dev_verification_token=None,
            verification_path=None,
        )

    # Supersede older unverified registrations for the same email
    await db.execute(
        update(CompanyRegistration)
        .where(CompanyRegistration.official_email == clean_email)
        .where(CompanyRegistration.status == "pending")
        .values(status="superseded")
    )

    raw_token = generate_opaque_token(32)
    reg = CompanyRegistration(
        company_name=clean_name,
        company_slug=clean_slug,
        official_email=clean_email,
        admin_name=payload.admin_name.strip(),
        password_hash=pw_hash,
        status="pending",
        profile={
            "industry": payload.industry.strip() if payload.industry else None,
            "company_size": payload.company_size.strip() if payload.company_size else None,
            "timezone": payload.timezone.strip() or "UTC",
        },
        verification_token_hash=hash_token(raw_token),
        expires_at=now + timedelta(minutes=settings.EMAIL_VERIFICATION_EXPIRE_MINUTES),
    )
    db.add(reg)
    await db.flush()
    await record_audit_log(
        db,
        actor_user_id=None,
        actor_ip=actor_ip,
        action="company.registration_submitted",
        resource_type="company_registration",
        resource_id=str(reg.id),
        changes={"company_slug": clean_slug},
        organization_id=LEGACY_ORG_ID,
    )
    await db.commit()

    email_result = await send_company_verification_email(
        recipient=clean_email,
        company_name=clean_name,
        verification_token=raw_token,
    )
    if email_result.sent:
        return CompanyRegisterResponse(
            accepted=True,
            requires_verification=True,
            email_sent=True,
            delivery_mode="smtp",
            message=(
                f"Verification email sent to {clean_email}. Verify your email to activate "
                f"'{clean_name}'."
            ),
            company_slug=clean_slug,
            dev_verification_token=None,
            verification_path=None,
        )

    return CompanyRegisterResponse(
        accepted=True,
        requires_verification=True,
        email_sent=False,
        delivery_mode="manual_dev_preview",
        message=(
            "No SMTP email provider is configured on this server; no verification email "
            "was sent. Use the development verification token below to activate this workspace."
        ),
        company_slug=clean_slug,
        dev_verification_token=raw_token,
        verification_path=f"/verify-email?token={raw_token}",
    )


async def resend_company_verification(
    db: AsyncSession,
    *,
    official_email: str,
    actor_ip: str | None,
) -> GenericAcceptedResponse:
    """Rotate verification token and attempt email resend without enumerating accounts."""
    settings = get_settings()
    clean_email = official_email.strip().lower()
    now = datetime.now(UTC)

    reg = (
        await db.execute(
            select(CompanyRegistration)
            .where(CompanyRegistration.official_email == clean_email)
            .where(CompanyRegistration.status == "pending")
            .where(CompanyRegistration.expires_at > now)
            .order_by(CompanyRegistration.created_at.desc())
            .with_for_update()
        )
    ).scalar_one_or_none()

    existing_user = (
        await db.execute(select(User.id).where(User.email == clean_email))
    ).scalar_one_or_none()

    if reg is not None and existing_user is None:
        raw_token = generate_opaque_token(32)
        reg.verification_token_hash = hash_token(raw_token)
        reg.expires_at = now + timedelta(minutes=settings.EMAIL_VERIFICATION_EXPIRE_MINUTES)
        await record_audit_log(
            db,
            actor_user_id=None,
            actor_ip=actor_ip,
            action="company.verification_resent",
            resource_type="company_registration",
            resource_id=str(reg.id),
            organization_id=LEGACY_ORG_ID,
        )
        await db.commit()
        delivery = await send_company_verification_email(
            recipient=clean_email,
            company_name=reg.company_name,
            verification_token=raw_token,
        )
        if delivery.sent:
            return GenericAcceptedResponse(
                accepted=True,
                email_sent=True,
                delivery_mode="smtp",
                message=(
                    "If a pending company registration exists for this email, verification "
                    "instructions have been dispatched."
                ),
            )
        return GenericAcceptedResponse(
            accepted=True,
            email_sent=False,
            delivery_mode=delivery.mode,
            message=delivery.message,
        )

    mode: Literal["smtp", "not_configured"] = (
        "not_configured" if not settings.email_configured else "smtp"
    )
    msg = (
        "No SMTP email provider is configured on this server; no verification email was sent."
        if not settings.email_configured
        else (
            "If a pending company registration exists for this email, verification "
            "instructions have been dispatched."
        )
    )
    return GenericAcceptedResponse(
        accepted=True,
        email_sent=False if not settings.email_configured else True,
        delivery_mode=mode,
        message=msg,
    )


async def verify_company_email(
    db: AsyncSession,
    *,
    raw_token: str,
    actor_ip: str | None,
) -> VerifyEmailResponse:
    """Verify email token and atomically provision Organization, User & org_admin membership."""
    token_digest = hash_token(raw_token.strip())
    now = datetime.now(UTC)

    reg = (
        await db.execute(
            select(CompanyRegistration)
            .where(CompanyRegistration.verification_token_hash == token_digest)
            .with_for_update()
        )
    ).scalar_one_or_none()

    if reg is None or reg.status != "pending":
        raise UnauthorizedError("Invalid or already used verification token")
    if reg.expires_at <= now:
        reg.status = "expired"
        await db.commit()
        raise UnauthorizedError("Verification token has expired; please register again")

    await _acquire_pg_lock(db, f"company_reg_slug:{reg.company_slug}")
    await _acquire_pg_lock(db, f"company_reg_email:{reg.official_email}")

    dup_org = (
        await db.execute(
            select(Organization.id).where(
                (Organization.slug == reg.company_slug)
                | (func.lower(Organization.name) == reg.company_name.lower())
            )
        )
    ).scalar_one_or_none()
    if dup_org is not None:
        raise ConflictError("Company workspace identifier is no longer available")

    dup_user = (
        await db.execute(select(User.id).where(User.email == reg.official_email))
    ).scalar_one_or_none()
    if dup_user is not None:
        raise ConflictError("Account email is already registered")

    profile_data = dict(reg.profile or {})
    tz = str(profile_data.get("timezone") or "UTC")

    org = Organization(
        name=reg.company_name,
        slug=reg.company_slug,
        status="active",
        is_default=False,
        onboarding_completed=False,
        profile=profile_data,
        settings=dict(_DEFAULT_ORG_SETTINGS),
    )
    db.add(org)
    await db.flush()

    admin_user = User(
        email=reg.official_email,
        full_name=reg.admin_name,
        password_hash=reg.password_hash,
        role="admin",
        default_organization_id=org.id,
        timezone=tz,
        is_active=True,
    )
    db.add(admin_user)
    await db.flush()

    membership = OrganizationMembership(
        organization_id=org.id,
        user_id=admin_user.id,
        role="org_admin",
        is_active=True,
    )
    db.add(membership)

    reg.status = "verified"
    reg.verified_at = now
    reg.organization_id = org.id

    await record_audit_log(
        db,
        actor_user_id=admin_user.id,
        actor_ip=actor_ip,
        action="company.registered_and_verified",
        resource_type="organization",
        resource_id=str(org.id),
        changes={"slug": org.slug},
        organization_id=org.id,
    )
    await db.commit()
    await db.refresh(org)

    logger.info("company_verified_and_created", organization_id=str(org.id), slug=org.slug)
    return VerifyEmailResponse(
        verified=True,
        message=f"Email verified. Workspace '{org.name}' is active; sign in to continue.",
        organization=serialize_org_summary(org, role="org_admin"),
        admin_email=admin_user.email,
    )


async def request_password_reset(
    db: AsyncSession,
    *,
    email: str,
    actor_ip: str | None,
) -> tuple[GenericAcceptedResponse, str | None]:
    """Create a single-use password reset token and attempt email delivery without enumeration."""
    settings = get_settings()
    clean_email = email.strip().lower()
    now = datetime.now(UTC)

    user = (
        await db.execute(
            select(User)
            .options(selectinload(User.memberships).joinedload(OrganizationMembership.organization))
            .where(User.email == clean_email)
        )
    ).scalar_one_or_none()

    issued_raw_token: str | None = None
    active_membership: OrganizationMembership | None = None
    if user is not None and user.is_active:
        for m in user.memberships or []:
            if m.is_active and m.organization is not None and m.organization.status == "active":
                if user.default_organization_id == m.organization_id:
                    active_membership = m
                    break
                if active_membership is None:
                    active_membership = m

    if user is not None and active_membership is not None:
        issued_raw_token = generate_opaque_token(32)
        await db.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.user_id == user.id)
            .where(PasswordResetToken.used_at.is_(None))
            .values(used_at=now)
        )
        db.add(
            PasswordResetToken(
                user_id=user.id,
                organization_id=active_membership.organization_id,
                token_hash=hash_token(issued_raw_token),
                expires_at=now + timedelta(minutes=settings.PASSWORD_RESET_EXPIRE_MINUTES),
                requested_ip=actor_ip,
            )
        )
        await record_audit_log(
            db,
            actor_user_id=user.id,
            actor_ip=actor_ip,
            action="auth.password_reset_requested",
            resource_type="user",
            resource_id=str(user.id),
            organization_id=active_membership.organization_id,
        )
        await db.commit()

        delivery = await send_password_reset_email(
            recipient=clean_email,
            reset_token=issued_raw_token,
        )
        if delivery.sent:
            return (
                GenericAcceptedResponse(
                    accepted=True,
                    email_sent=True,
                    delivery_mode="smtp",
                    message=(
                        "If an active account matches that email, password reset "
                        "instructions were sent."
                    ),
                ),
                issued_raw_token,
            )
        return (
            GenericAcceptedResponse(
                accepted=True,
                email_sent=False,
                delivery_mode=delivery.mode,
                message=delivery.message,
            ),
            issued_raw_token,
        )

    # Constant-shape response whether account exists or not
    if settings.email_configured:
        return (
            GenericAcceptedResponse(
                accepted=True,
                email_sent=True,
                delivery_mode="smtp",
                message=(
                    "If an active account matches that email, password reset "
                    "instructions were sent."
                ),
            ),
            None,
        )
    return (
        GenericAcceptedResponse(
            accepted=True,
            email_sent=False,
            delivery_mode="not_configured",
            message=(
                "No SMTP email provider is configured on this server; no reset email was sent."
            ),
        ),
        None,
    )


async def confirm_password_reset(
    db: AsyncSession,
    *,
    raw_token: str,
    new_password: str,
    actor_ip: str | None,
) -> uuid.UUID:
    """Verify single-use reset token, update Argon2id password, and revoke active sessions."""
    now = datetime.now(UTC)
    digest = hash_token(raw_token.strip())

    token_row = (
        await db.execute(
            select(PasswordResetToken)
            .where(PasswordResetToken.token_hash == digest)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if token_row is None or token_row.used_at is not None or token_row.expires_at <= now:
        raise UnauthorizedError("Invalid or expired password reset token")

    user = (
        await db.execute(
            select(User)
            .options(selectinload(User.memberships).joinedload(OrganizationMembership.organization))
            .where(User.id == token_row.user_id)
        )
    ).scalar_one_or_none()
    if user is None or not user.is_active:
        raise UnauthorizedError("Account unavailable")

    has_active_org = any(
        m.is_active and m.organization is not None and m.organization.status == "active"
        for m in (user.memberships or [])
    )
    if not has_active_org:
        raise ForbiddenError("Organization account is suspended or inactive")

    user.password_hash = hash_password(new_password)
    token_row.used_at = now
    await db.execute(
        update(PasswordResetToken)
        .where(PasswordResetToken.user_id == user.id)
        .where(PasswordResetToken.used_at.is_(None))
        .values(used_at=now)
    )
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id)
        .where(RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    await record_audit_log(
        db,
        actor_user_id=user.id,
        actor_ip=actor_ip,
        action="auth.password_reset_completed",
        resource_type="user",
        resource_id=str(user.id),
        organization_id=token_row.organization_id,
    )
    user_id = user.id
    await db.commit()
    return user_id


async def get_organization_by_id(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    my_role: str | None = None,
) -> OrganizationOut:
    org = (
        await db.execute(select(Organization).where(Organization.id == organization_id))
    ).scalar_one_or_none()
    if org is None:
        raise NotFoundError("Organization not found")
    return serialize_organization(org, role=my_role)


async def update_organization_profile(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    payload: OrganizationProfileUpdate,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
    my_role: str | None = None,
) -> OrganizationOut:
    org = (
        await db.execute(
            select(Organization).where(Organization.id == organization_id).with_for_update()
        )
    ).scalar_one_or_none()
    if org is None:
        raise NotFoundError("Organization not found")

    changes: dict[str, object] = {}
    if payload.name is not None:
        clean_name = payload.name.strip()
        if clean_name.lower() != org.name.lower():
            dup = (
                await db.execute(
                    select(Organization.id)
                    .where(func.lower(Organization.name) == clean_name.lower())
                    .where(Organization.id != organization_id)
                )
            ).scalar_one_or_none()
            if dup is not None:
                raise ConflictError("Another organization already uses this company name")
            changes["name"] = {"from": org.name, "to": clean_name}
            org.name = clean_name

    profile = dict(org.profile or {})
    for field in (
        "industry",
        "company_size",
        "primary_region",
        "timezone",
        "support_email",
        "website",
    ):
        val = getattr(payload, field)
        if val is not None or field in payload.model_fields_set:
            profile[field] = val.strip() if isinstance(val, str) else val
            changes[field] = profile[field]
    org.profile = profile

    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="organization.profile_updated",
        resource_type="organization",
        resource_id=str(org.id),
        changes=changes,
        organization_id=org.id,
    )
    await db.commit()
    await db.refresh(org)
    return serialize_organization(org, role=my_role)


async def update_organization_settings(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    payload: OrganizationSettingsUpdate,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
    my_role: str | None = None,
) -> OrganizationOut:
    org = (
        await db.execute(
            select(Organization).where(Organization.id == organization_id).with_for_update()
        )
    ).scalar_one_or_none()
    if org is None:
        raise NotFoundError("Organization not found")

    settings_dict = {**_DEFAULT_ORG_SETTINGS, **(org.settings or {})}
    changes: dict[str, object] = {}
    for field in (
        "correlation_window_seconds",
        "auto_resolve_grace_seconds",
        "alert_retention_days",
        "slack_notifications_enabled",
        "webpush_enabled",
    ):
        val = getattr(payload, field)
        if val is not None:
            settings_dict[field] = val
            changes[field] = val
    org.settings = settings_dict

    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="organization.settings_updated",
        resource_type="organization",
        resource_id=str(org.id),
        changes=changes,
        organization_id=org.id,
    )
    await db.commit()
    await db.refresh(org)
    return serialize_organization(org, role=my_role)


async def complete_company_onboarding(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    payload: OnboardingCompleteRequest,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
    my_role: str | None = None,
) -> OnboardingCompleteResponse:
    """Finalize initial company profile, optional team/service/API key & onboarding status."""
    org = (
        await db.execute(
            select(Organization).where(Organization.id == organization_id).with_for_update()
        )
    ).scalar_one_or_none()
    if org is None:
        raise NotFoundError("Organization not found")

    profile = dict(org.profile or {})
    if payload.industry is not None:
        profile["industry"] = payload.industry.strip() or None
    if payload.company_size is not None:
        profile["company_size"] = payload.company_size.strip() or None
    if payload.primary_region is not None:
        profile["primary_region"] = payload.primary_region.strip() or None
    if payload.timezone:
        profile["timezone"] = payload.timezone.strip() or "UTC"
    org.profile = profile

    settings_dict = {**_DEFAULT_ORG_SETTINGS, **(org.settings or {})}
    if payload.correlation_window_seconds is not None:
        settings_dict["correlation_window_seconds"] = payload.correlation_window_seconds
    if payload.auto_resolve_grace_seconds is not None:
        settings_dict["auto_resolve_grace_seconds"] = payload.auto_resolve_grace_seconds
    org.settings = settings_dict

    created_team: Team | None = None
    if payload.initial_team_name and payload.initial_team_name.strip():
        t_name = payload.initial_team_name.strip()
        t_slug = slugify_company_name(t_name) or f"team-{uuid.uuid4().hex[:6]}"
        existing_team = (
            await db.execute(
                select(Team).where(
                    Team.organization_id == organization_id,
                    (Team.slug == t_slug) | (Team.name == t_name),
                )
            )
        ).scalar_one_or_none()
        if existing_team is None:
            created_team = Team(
                organization_id=organization_id,
                name=t_name,
                slug=t_slug,
                description="Primary incident response team created during onboarding",
            )
            db.add(created_team)
            await db.flush()
            db.add(
                TeamMember(
                    organization_id=organization_id,
                    team_id=created_team.id,
                    user_id=actor_user_id,
                    team_role="lead",
                )
            )
        else:
            created_team = existing_team

    created_service_slug: str | None = None
    if payload.initial_service_name and payload.initial_service_name.strip():
        s_name = payload.initial_service_name.strip()
        s_slug = (
            payload.initial_service_slug
            or slugify_company_name(s_name)
            or f"svc-{uuid.uuid4().hex[:6]}"
        )
        existing_svc = (
            await db.execute(
                select(Service).where(
                    Service.organization_id == organization_id,
                    Service.slug == s_slug,
                )
            )
        ).scalar_one_or_none()
        if existing_svc is None:
            db.add(
                Service(
                    organization_id=organization_id,
                    slug=s_slug,
                    name=s_name,
                    owner_team_id=created_team.id if created_team else None,
                    default_severity=payload.initial_service_severity,
                )
            )
            created_service_slug = s_slug
        else:
            created_service_slug = existing_svc.slug

    initial_plaintext: str | None = None
    initial_prefix: str | None = None
    if payload.generate_initial_api_key:
        initial_plaintext, initial_prefix, digest = generate_api_key()
        db.add(
            ApiKey(
                organization_id=organization_id,
                name=f"{org.slug} Primary Alertmanager Key",
                key_prefix=initial_prefix,
                key_hash=digest,
                scopes=["ingest:alerts"],
                created_by=actor_user_id,
                is_active=True,
            )
        )

    org.onboarding_completed = True
    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="organization.onboarding_completed",
        resource_type="organization",
        resource_id=str(org.id),
        changes={
            "team_slug": created_team.slug if created_team else None,
            "service_slug": created_service_slug,
            "generated_api_key": bool(initial_prefix),
        },
        organization_id=org.id,
    )
    await db.commit()
    await db.refresh(org)

    return OnboardingCompleteResponse(
        organization=serialize_organization(org, role=normalize_org_role(my_role or "org_admin")),
        created_team_slug=created_team.slug if created_team else None,
        created_service_slug=created_service_slug,
        initial_api_key_plaintext=initial_plaintext,
        initial_api_key_prefix=initial_prefix,
    )


async def skip_company_onboarding(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
    my_role: str | None = None,
) -> OrganizationOut:
    org = (
        await db.execute(
            select(Organization).where(Organization.id == organization_id).with_for_update()
        )
    ).scalar_one_or_none()
    if org is None:
        raise NotFoundError("Organization not found")
    org.onboarding_completed = True
    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="organization.onboarding_skipped",
        resource_type="organization",
        resource_id=str(org.id),
        organization_id=org.id,
    )
    await db.commit()
    await db.refresh(org)
    return serialize_organization(org, role=my_role)
