"""Authentication, rotating refresh tokens, user administration, and API key management."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import ConflictError, NotFoundError, UnauthorizedError
from app.core.security import (
    create_access_token,
    encrypt_secret,
    generate_api_key,
    generate_opaque_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.models.notification import ApiKey
from app.models.user import RefreshToken, User
from app.schemas.auth import (
    ApiKeyCreatedOut,
    ApiKeyOut,
    UserCreate,
    UserOut,
    UserUpdate,
)
from app.services.audit_service import record_audit_log


async def authenticate_user(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    device_info: str | None,
    ip_address: str | None,
) -> tuple[User, str, str]:
    """Verify credentials and issue (user, access_token, raw_refresh_token)."""
    normalized_email = email.strip().lower()
    result = await db.execute(select(User).where(User.email == normalized_email))
    user = result.scalar_one_or_none()

    if user is None or not verify_password(password, user.password_hash):
        await record_audit_log(
            db,
            actor_user_id=user.id if user else None,
            actor_ip=ip_address,
            action="auth.login_failed",
            resource_type="user",
            resource_id=normalized_email,
        )
        await db.commit()
        raise UnauthorizedError("Invalid email or password")

    if not user.is_active:
        raise UnauthorizedError("User account is disabled")

    settings = get_settings()
    now = datetime.now(UTC)
    user.last_login_at = now

    raw_refresh = generate_opaque_token(32)
    refresh_row = RefreshToken(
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
        resource_id=str(user.id),
    )
    await db.commit()
    await db.refresh(user)

    access_token = create_access_token(
        subject=str(user.id),
        role=user.role,
        email=user.email,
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
        )
        await db.commit()
        raise UnauthorizedError("Refresh token reuse detected; session revoked")

    if current.expires_at <= now:
        raise UnauthorizedError("Refresh token expired")

    user_res = await db.execute(select(User).where(User.id == current.user_id))
    user = user_res.scalar_one_or_none()
    if user is None or not user.is_active:
        raise UnauthorizedError("Account unavailable")

    settings = get_settings()
    next_raw = generate_opaque_token(32)
    next_hash = hash_token(next_raw)

    current.revoked_at = now
    current.replaced_by_hash = next_hash

    replacement = RefreshToken(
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
        subject=str(user.id),
        role=user.role,
        email=user.email,
    )
    return user, access_token, next_raw


async def _revoke_user_refresh_tokens(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    now: datetime,
) -> None:
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id)
        .where(RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )


async def revoke_refresh_token(
    db: AsyncSession,
    *,
    raw_refresh_token: str | None,
) -> uuid.UUID | None:
    """Revoke the token family associated with the supplied refresh cookie."""
    if not raw_refresh_token:
        return None
    token_digest = hash_token(raw_refresh_token)
    result = await db.execute(
        select(RefreshToken).where(RefreshToken.token_hash == token_digest)
    )
    token = result.scalar_one_or_none()
    if token is None:
        return None
    now = datetime.now(UTC)
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.token_family_id == token.token_family_id)
        .where(RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    await db.commit()
    return token.user_id


async def create_user(
    db: AsyncSession,
    payload: UserCreate,
    actor_user_id: uuid.UUID | None,
    actor_ip: str | None,
) -> UserOut:
    """Create a new platform user with Argon2id password hash."""
    email = payload.email.strip().lower()
    existing = await db.execute(select(User).where(User.email == email))
    if existing.scalar_one_or_none() is not None:
        raise ConflictError(f"User with email '{email}' already exists")

    user = User(
        email=email,
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        timezone=payload.timezone,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="user.created",
        resource_type="user",
        resource_id=str(user.id),
        changes={"email": email, "role": payload.role},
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
) -> UserOut:
    """Update user profile, role, activation state, or password reset with lockout guards."""
    res = await db.execute(select(User).where(User.id == user_id))
    user = res.scalar_one_or_none()
    if user is None:
        raise NotFoundError("User not found")

    if actor_user_id == user_id and payload.is_active is False:
        raise ConflictError("Administrators cannot deactivate their own account")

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

    now = datetime.now(UTC)
    revoke_sessions = False
    changes: dict[str, object] = {}

    if payload.full_name is not None:
        changes["full_name"] = payload.full_name
        user.full_name = payload.full_name.strip()
    if payload.role is not None and payload.role != user.role:
        changes["role"] = {"from": user.role, "to": payload.role}
        user.role = payload.role
        revoke_sessions = True
    if payload.is_active is not None and payload.is_active != user.is_active:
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
        await _revoke_user_refresh_tokens(db, user_id=user.id, now=now)
        changes["sessions_revoked"] = True

    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="user.updated",
        resource_type="user",
        resource_id=str(user.id),
        changes=changes,
    )
    await db.commit()
    await db.refresh(user)
    return UserOut.model_validate(user)


async def change_own_password(
    db: AsyncSession,
    *,
    user: User,
    current_password: str,
    new_password: str,
    actor_ip: str | None,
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
) -> ApiKeyCreatedOut:
    """Create a scoped API key for Alertmanager webhook ingestion."""
    plaintext_key, prefix, key_digest = generate_api_key()
    hmac_secret = generate_opaque_token(24) if enable_hmac else None
    encrypted_hmac = encrypt_secret(hmac_secret) if hmac_secret else None

    record = ApiKey(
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


async def list_api_keys(db: AsyncSession) -> list[ApiKeyOut]:
    res = await db.execute(select(ApiKey).order_by(ApiKey.created_at.desc()))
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
) -> None:
    res = await db.execute(select(ApiKey).where(ApiKey.id == key_id))
    api_key = res.scalar_one_or_none()
    if api_key is None:
        raise NotFoundError("API key not found")
    api_key.is_active = False
    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="api_key.revoked",
        resource_type="api_key",
        resource_id=str(api_key.id),
    )
    await db.commit()
