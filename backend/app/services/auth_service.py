"""Authentication, rotating refresh tokens, org-scoped user administration, and API keys."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.core.config import get_settings
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, UnauthorizedError
from app.core.security import (
    create_access_token,
    encrypt_secret,
    generate_api_key,
    generate_opaque_token,
    hash_password,
    hash_token,
    normalize_org_role,
    to_legacy_user_role,
    verify_password,
)
from app.models.notification import ApiKey, PushSubscription
from app.models.organization import LEGACY_ORG_ID, OrganizationMembership
from app.models.user import RefreshToken, User
from app.schemas.auth import (
    ApiKeyCreatedOut,
    ApiKeyOut,
    UserCreate,
    UserOut,
    UserUpdate,
)
from app.services.audit_service import record_audit_log


def _select_active_membership(
    user: User,
    requested_org_id: uuid.UUID | None = None,
) -> OrganizationMembership | None:
    memberships = [
        m
        for m in (getattr(user, "memberships", None) or [])
        if m.is_active and m.organization is not None and m.organization.status == "active"
    ]
    if requested_org_id is not None:
        for m in memberships:
            if m.organization_id == requested_org_id:
                return m
        return None
    if user.default_organization_id is not None:
        for m in memberships:
            if m.organization_id == user.default_organization_id:
                return m
    return memberships[0] if memberships else None


async def authenticate_user(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    device_info: str | None,
    ip_address: str | None,
    organization_id: uuid.UUID | None = None,
) -> tuple[User, str, str]:
    """Verify credentials & active org membership and issue (user, access_token, raw_refresh)."""
    normalized_email = email.strip().lower()
    result = await db.execute(
        select(User)
        .options(selectinload(User.memberships).joinedload(OrganizationMembership.organization))
        .where(User.email == normalized_email)
    )
    user = result.scalar_one_or_none()

    if user is None or not verify_password(password, user.password_hash):
        await record_audit_log(
            db,
            actor_user_id=user.id if user else None,
            actor_ip=ip_address,
            action="auth.login_failed",
            resource_type="user",
            resource_id=normalized_email,
            organization_id=getattr(user, "default_organization_id", None) or LEGACY_ORG_ID,
        )
        await db.commit()
        raise UnauthorizedError("Invalid email or password")

    if not user.is_active:
        raise UnauthorizedError("User account is disabled")

    membership = _select_active_membership(user, organization_id)
    if membership is None:
        await record_audit_log(
            db,
            actor_user_id=user.id,
            actor_ip=ip_address,
            action="auth.login_denied_org",
            resource_type="user",
            resource_id=str(user.id),
            organization_id=user.default_organization_id or LEGACY_ORG_ID,
        )
        await db.commit()
        raise ForbiddenError("Organization is suspended or user has no active membership")

    active_org_id = membership.organization_id
    active_org_role = membership.role
    user_id_str = str(user.id)
    user_role = user.role
    user_email = user.email
    settings = get_settings()
    now = datetime.now(UTC)
    user.last_login_at = now

    raw_refresh = generate_opaque_token(32)
    refresh_row = RefreshToken(
        organization_id=active_org_id,
        user_id=user.id,
        token_family_id=uuid.uuid4(),
        token_hash=hash_token(raw_refresh),
        device_info=device_info,
        ip_address=ip_address,
        expires_at=now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
        created_at=now,
    )
    db.add(refresh_row)
    await record_audit_log(
        db,
        actor_user_id=user.id,
        actor_ip=ip_address,
        action="auth.login_succeeded",
        resource_type="user",
        resource_id=user_id_str,
        organization_id=active_org_id,
    )
    await db.commit()
    await db.refresh(user)

    access_token = create_access_token(
        subject=user_id_str,
        role=user_role,
        email=user_email,
        org_id=str(active_org_id),
        org_role=active_org_role,
    )
    return user, access_token, raw_refresh


async def rotate_refresh_token(
    db: AsyncSession,
    *,
    raw_refresh_token: str,
    ip_address: str | None,
) -> tuple[User, str, str]:
    """Rotate refresh token; revoke entire token family if reuse is detected."""
    token_digest = hash_token(raw_refresh_token)
    result = await db.execute(
        select(RefreshToken).where(RefreshToken.token_hash == token_digest).with_for_update()
    )
    current = result.scalar_one_or_none()

    if current is None:
        raise UnauthorizedError("Invalid refresh token")

    now = datetime.now(UTC)
    tok_org_id = getattr(current, "organization_id", None) or LEGACY_ORG_ID
    # Reuse detection: token was already rotated or explicitly revoked
    if current.revoked_at is not None or current.replaced_by_hash is not None:
        await db.execute(
            update(RefreshToken)
            .where(RefreshToken.token_family_id == current.token_family_id)
            .where(RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        await record_audit_log(
            db,
            actor_user_id=current.user_id,
            actor_ip=ip_address,
            action="auth.refresh_reuse_detected",
            resource_type="refresh_token",
            resource_id=str(current.token_family_id),
            organization_id=tok_org_id,
        )
        await db.commit()
        raise UnauthorizedError("Refresh token reuse detected; session revoked")

    if current.expires_at <= now:
        raise UnauthorizedError("Refresh token expired")

    user_res = await db.execute(
        select(User)
        .options(selectinload(User.memberships).joinedload(OrganizationMembership.organization))
        .where(User.id == current.user_id)
    )
    user = user_res.scalar_one_or_none()
    if user is None or not user.is_active:
        raise UnauthorizedError("Account unavailable")

    membership = _select_active_membership(user, tok_org_id)
    if membership is None:
        raise ForbiddenError("Organization membership inactive or organization suspended")

    active_org_role = membership.role
    user_id_str = str(user.id)
    user_role = user.role
    user_email = user.email
    settings = get_settings()
    next_raw = generate_opaque_token(32)
    next_hash = hash_token(next_raw)

    current.revoked_at = now
    current.replaced_by_hash = next_hash

    replacement = RefreshToken(
        organization_id=tok_org_id,
        user_id=user.id,
        token_family_id=current.token_family_id,
        token_hash=next_hash,
        device_info=current.device_info,
        ip_address=ip_address,
        expires_at=now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
        created_at=now,
    )
    db.add(replacement)
    await db.commit()

    access_token = create_access_token(
        subject=user_id_str,
        role=user_role,
        email=user_email,
        org_id=str(tok_org_id),
        org_role=active_org_role,
    )
    return user, access_token, next_raw


async def _revoke_user_refresh_tokens(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    now: datetime,
    organization_id: uuid.UUID | None = None,
) -> None:
    stmt = (
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id)
        .where(RefreshToken.revoked_at.is_(None))
    )
    if organization_id is not None:
        stmt = stmt.where(RefreshToken.organization_id == organization_id)
    await db.execute(stmt.values(revoked_at=now))


async def revoke_refresh_session(
    db: AsyncSession,
    *,
    raw_refresh_token: str | None,
) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """Revoke refresh token family and return (user_id, organization_id)."""
    if not raw_refresh_token:
        return None, None
    token_digest = hash_token(raw_refresh_token)
    result = await db.execute(
        select(RefreshToken).where(RefreshToken.token_hash == token_digest)
    )
    token = result.scalar_one_or_none()
    if token is None:
        return None, None
    now = datetime.now(UTC)
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.token_family_id == token.token_family_id)
        .where(RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    await db.commit()
    return token.user_id, getattr(token, "organization_id", LEGACY_ORG_ID)


async def revoke_refresh_token(
    db: AsyncSession,
    *,
    raw_refresh_token: str | None,
) -> uuid.UUID | None:
    """Revoke the token family associated with the supplied refresh cookie."""
    user_id, _ = await revoke_refresh_session(db, raw_refresh_token=raw_refresh_token)
    return user_id


async def list_organization_users(
    db: AsyncSession,
    organization_id: uuid.UUID,
) -> list[UserOut]:
    """List users belonging to this organization with org-scoped roles and active status."""
    res = await db.execute(
        select(User, OrganizationMembership.role, OrganizationMembership.is_active)
        .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
        .where(OrganizationMembership.organization_id == organization_id)
        .order_by(User.full_name.asc())
    )
    return [
        UserOut.model_validate(u).model_copy(
            update={
                "role": to_legacy_user_role(org_role),
                "is_active": bool(u.is_active and mem_active),
            }
        )
        for u, org_role, mem_active in res.all()
    ]


async def create_user(
    db: AsyncSession,
    payload: UserCreate,
    actor_user_id: uuid.UUID | None,
    actor_ip: str | None,
    organization_id: uuid.UUID | None = None,
) -> UserOut:
    """Create a new user account and bind membership to the active organization."""
    target_org_id = organization_id or LEGACY_ORG_ID
    email = payload.email.strip().lower()
    existing = await db.execute(select(User).where(User.email == email))
    if existing.scalar_one_or_none() is not None:
        raise ConflictError(f"User with email '{email}' already exists")

    user = User(
        email=email,
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        default_organization_id=target_org_id,
        timezone=payload.timezone,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    db.add(
        OrganizationMembership(
            organization_id=target_org_id,
            user_id=user.id,
            role=normalize_org_role(payload.role, strict=True),
            is_active=True,
            invited_by=actor_user_id,
        )
    )
    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="user.created",
        resource_type="user",
        resource_id=str(user.id),
        changes={"email": email, "role": payload.role},
        organization_id=target_org_id,
    )
    await db.commit()
    await db.refresh(user)
    return UserOut.model_validate(user)


async def update_user(
    db: AsyncSession,
    user_id: uuid.UUID,
    payload: UserUpdate,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
    organization_id: uuid.UUID | None = None,
) -> UserOut:
    """Update user profile, role, activation state, or password with per-org lockout guards."""
    if organization_id is None:
        res = await db.execute(select(User).where(User.id == user_id))
        user = res.scalar_one_or_none()
        if user is None:
            raise NotFoundError("User not found")
        membership: OrganizationMembership | None = None
    else:
        mem_res = await db.execute(
            select(OrganizationMembership)
            .options(joinedload(OrganizationMembership.user))
            .where(OrganizationMembership.organization_id == organization_id)
            .where(OrganizationMembership.user_id == user_id)
        )
        membership = mem_res.scalar_one_or_none()
        if membership is None or membership.user is None:
            raise NotFoundError("User not found in organization")
        user = membership.user

    if actor_user_id == user_id and payload.is_active is False:
        raise ConflictError("Administrators cannot deactivate their own account")

    if organization_id is None:
        will_lose_admin = (user.role == "admin" and user.is_active) and (
            (payload.role is not None and payload.role != "admin") or payload.is_active is False
        )
        if will_lose_admin:
            other_admins = int(
                (
                    await db.execute(
                        select(func.count(User.id))
                        .where(User.role == "admin")
                        .where(User.is_active.is_(True))
                        .where(User.id != user_id)
                    )
                ).scalar_one()
            )
            if other_admins == 0:
                raise ConflictError("Cannot demote or deactivate the last active administrator")
    else:
        target_org_role = (
            normalize_org_role(payload.role, strict=True) if payload.role is not None else None
        )
        will_lose_org_admin = (
            membership is not None
            and membership.role == "org_admin"
            and membership.is_active
            and (
                (target_org_role is not None and target_org_role != "org_admin")
                or payload.is_active is False
            )
        )
        if will_lose_org_admin:
            other_org_admins = int(
                (
                    await db.execute(
                        select(func.count(OrganizationMembership.id))
                        .where(OrganizationMembership.organization_id == organization_id)
                        .where(OrganizationMembership.role == "org_admin")
                        .where(OrganizationMembership.is_active.is_(True))
                        .where(OrganizationMembership.user_id != user_id)
                    )
                ).scalar_one()
            )
            if other_org_admins == 0:
                raise ConflictError("Cannot demote or deactivate the last active administrator")

    now = datetime.now(UTC)
    revoke_sessions = False
    changes: dict[str, object] = {}

    if payload.full_name is not None:
        changes["full_name"] = payload.full_name
        user.full_name = payload.full_name.strip()
    if payload.role is not None:
        if membership is not None:
            new_org_role = normalize_org_role(payload.role, strict=True)
            if new_org_role != membership.role:
                changes["role"] = {"from": membership.role, "to": new_org_role}
                membership.role = new_org_role
                revoke_sessions = True
            if user.default_organization_id == organization_id and payload.role != user.role:
                user.role = payload.role
        elif payload.role != user.role:
            changes["role"] = {"from": user.role, "to": payload.role}
            user.role = payload.role
            revoke_sessions = True
    if payload.is_active is not None:
        if membership is not None:
            if payload.is_active != membership.is_active:
                changes["is_active"] = payload.is_active
                membership.is_active = payload.is_active
            if payload.is_active is False:
                other_active = int(
                    (
                        await db.execute(
                            select(func.count(OrganizationMembership.id))
                            .where(OrganizationMembership.user_id == user.id)
                            .where(OrganizationMembership.organization_id != organization_id)
                            .where(OrganizationMembership.is_active.is_(True))
                        )
                    ).scalar_one()
                )
                if other_active == 0:
                    user.is_active = False
                revoke_sessions = True
            else:
                user.is_active = True
        elif payload.is_active != user.is_active:
            changes["is_active"] = payload.is_active
            user.is_active = payload.is_active
            if not payload.is_active:
                revoke_sessions = True
    if payload.timezone is not None:
        changes["timezone"] = payload.timezone
        user.timezone = payload.timezone
    if payload.password is not None:
        user.password_hash = hash_password(payload.password)
        changes["password_reset"] = True
        revoke_sessions = True

    if revoke_sessions:
        await _revoke_user_refresh_tokens(
            db,
            user_id=user.id,
            now=now,
            organization_id=organization_id,
        )
        changes["sessions_revoked"] = True
        if payload.is_active is False:
            push_deact = (
                update(PushSubscription)
                .where(PushSubscription.user_id == user.id)
                .where(PushSubscription.is_active.is_(True))
                .values(is_active=False)
            )
            if organization_id is not None:
                push_deact = push_deact.where(PushSubscription.organization_id == organization_id)
            await db.execute(push_deact)

    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="user.updated",
        resource_type="user",
        resource_id=str(user.id),
        changes=changes,
        organization_id=organization_id or LEGACY_ORG_ID,
    )
    await db.commit()
    await db.refresh(user)
    if membership is not None:
        return UserOut.model_validate(user).model_copy(
            update={
                "role": to_legacy_user_role(membership.role),
                "is_active": bool(user.is_active and membership.is_active),
            }
        )
    return UserOut.model_validate(user)


async def change_own_password(
    db: AsyncSession,
    *,
    user: User,
    current_password: str,
    new_password: str,
    actor_ip: str | None,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> None:
    """Verify current password, store Argon2id hash, and revoke active refresh sessions."""
    if not verify_password(current_password, user.password_hash):
        raise UnauthorizedError("Current password is incorrect")

    now = datetime.now(UTC)
    user.password_hash = hash_password(new_password)
    await _revoke_user_refresh_tokens(db, user_id=user.id, now=now)
    await record_audit_log(
        db,
        actor_user_id=user.id,
        actor_ip=actor_ip,
        action="auth.password_changed",
        resource_type="user",
        resource_id=str(user.id),
        organization_id=organization_id,
    )
    await db.commit()


async def create_api_key(
    db: AsyncSession,
    *,
    name: str,
    scopes: list[str],
    enable_hmac: bool,
    expires_at: datetime | None,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> ApiKeyCreatedOut:
    """Create an organization-scoped API key for Alertmanager webhook ingestion."""
    plaintext_key, prefix, key_digest = generate_api_key()
    hmac_secret = generate_opaque_token(24) if enable_hmac else None
    encrypted_hmac = encrypt_secret(hmac_secret) if hmac_secret else None

    record = ApiKey(
        organization_id=organization_id,
        name=name.strip(),
        key_prefix=prefix,
        key_hash=key_digest,
        hmac_secret_encrypted=encrypted_hmac,
        scopes=scopes,
        created_by=actor_user_id,
        is_active=True,
        expires_at=expires_at,
    )
    db.add(record)
    await db.flush()
    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="api_key.created",
        resource_type="api_key",
        resource_id=str(record.id),
        changes={"name": record.name, "scopes": scopes, "has_hmac": enable_hmac},
        organization_id=organization_id,
    )
    await db.commit()
    await db.refresh(record)

    return ApiKeyCreatedOut(
        id=record.id,
        name=record.name,
        key_prefix=record.key_prefix,
        scopes=record.scopes,
        is_active=record.is_active,
        has_hmac=record.hmac_secret_encrypted is not None,
        last_used_at=record.last_used_at,
        expires_at=record.expires_at,
        created_at=record.created_at,
        plaintext_key=plaintext_key,
        hmac_secret=hmac_secret,
    )


async def list_api_keys(
    db: AsyncSession,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> list[ApiKeyOut]:
    res = await db.execute(
        select(ApiKey)
        .where(ApiKey.organization_id == organization_id)
        .order_by(ApiKey.created_at.desc())
    )
    keys = res.scalars().all()
    return [
        ApiKeyOut(
            id=k.id,
            name=k.name,
            key_prefix=k.key_prefix,
            scopes=k.scopes,
            is_active=k.is_active,
            has_hmac=k.hmac_secret_encrypted is not None,
            last_used_at=k.last_used_at,
            expires_at=k.expires_at,
            created_at=k.created_at,
        )
        for k in keys
    ]


async def revoke_api_key(
    db: AsyncSession,
    key_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
    organization_id: uuid.UUID = LEGACY_ORG_ID,
) -> None:
    res = await db.execute(
        select(ApiKey)
        .where(ApiKey.id == key_id)
        .where(ApiKey.organization_id == organization_id)
    )
    api_key = res.scalar_one_or_none()
    if api_key is None:
        raise NotFoundError("API key not found")
    api_key.is_active = False
    if api_key.revoked_at is None:
        api_key.revoked_at = datetime.now(UTC)
    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="api_key.revoked",
        resource_type="api_key",
        resource_id=str(api_key.id),
        organization_id=organization_id,
    )
    await db.commit()
