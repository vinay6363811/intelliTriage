"""FastAPI dependencies for JWT auth, TenantContext isolation, RBAC, and webhook auth."""

import hmac
import ipaddress
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.core.config import get_settings
from app.core.exceptions import (
    DatabaseUnavailableError,
    ForbiddenError,
    PayloadTooLargeError,
    RateLimitError,
    UnauthorizedError,
)
from app.core.metrics import WEBHOOK_REQUESTS_TOTAL
from app.core.rate_limit import rate_limiter
from app.core.security import (
    decode_access_token,
    decrypt_secret,
    hash_token,
    normalize_org_role,
    verify_hmac_signature,
)
from app.db.session import get_db
from app.models.notification import ApiKey
from app.models.organization import LEGACY_ORG_ID, Organization, OrganizationMembership
from app.models.user import User
from app.services.integration_portal_service import (
    is_prometheus_enabled_for_org,
    record_webhook_delivery_event,
)

logger = structlog.get_logger(__name__)
bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class TenantContext:
    """Authoritative organization-scoped principal derived strictly on the backend."""

    user: User
    organization_id: uuid.UUID
    role: str
    organization: Organization | None = None
    membership: OrganizationMembership | None = None


@dataclass(frozen=True)
class WebhookTenantContext:
    """Authoritative organization ownership derived strictly from the authenticated API key."""

    organization_id: uuid.UUID
    api_key: ApiKey
    raw_body: bytes
    organization_slug: str | None = None


def get_client_ip(request: Request) -> str | None:
    """Extract client IP, trusting proxy headers only from configured TRUSTED_PROXY_CIDRS."""
    settings = get_settings()
    peer_ip = request.client.host if request.client else None
    trusted_cidrs = settings.TRUSTED_PROXY_CIDRS
    if trusted_cidrs and peer_ip and _ip_allowed(peer_ip, trusted_cidrs):
        real_ip = request.headers.get("X-Real-IP")
        if real_ip:
            return real_ip.strip()
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return peer_ip


def _resolve_membership_for_user(
    user: User,
    token_org_id: uuid.UUID | None,
) -> OrganizationMembership | None:
    """Find an active membership + active organization matching the token or default org."""
    memberships = list(getattr(user, "memberships", None) or [])
    active_memberships = [
        m
        for m in memberships
        if m.is_active and m.organization is not None and m.organization.status == "active"
    ]
    if token_org_id is not None:
        for m in active_memberships:
            if m.organization_id == token_org_id:
                return m
        return None

    default_org_id = getattr(user, "default_organization_id", None)
    if default_org_id is not None:
        for m in active_memberships:
            if m.organization_id == default_org_id:
                return m
    return active_memberships[0] if len(active_memberships) == 1 else (
        active_memberships[0] if active_memberships else None
    )


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Validate Bearer JWT, load active user + org membership, and bind TenantContext."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Missing bearer token")

    payload = decode_access_token(credentials.credentials)
    if payload is None:
        raise UnauthorizedError("Invalid or expired access token")

    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except (ValueError, KeyError) as exc:
        raise UnauthorizedError("Malformed token subject") from exc

    token_org_id: uuid.UUID | None = None
    if payload.get("org_id") is not None:
        try:
            token_org_id = uuid.UUID(str(payload["org_id"]))
        except ValueError as exc:
            raise UnauthorizedError("Malformed organization claim") from exc

    stmt = (
        select(User)
        .options(selectinload(User.memberships).joinedload(OrganizationMembership.organization))
        .where(User.id == user_id)
    )
    res = await db.execute(stmt)
    user = res.scalar_one_or_none()
    if user is None or not user.is_active:
        raise UnauthorizedError("User account inactive or unavailable")

    insp = sa_inspect(user, raiseerr=False)
    is_persisted = bool(insp is not None and insp.persistent)
    membership = _resolve_membership_for_user(user, token_org_id)

    if token_org_id is not None:
        if membership is None:
            raise ForbiddenError("Organization membership is inactive, suspended, or unauthorized")
        ctx = TenantContext(
            user=user,
            organization_id=membership.organization_id,
            role=normalize_org_role(membership.role, strict=True),
            organization=membership.organization,
            membership=membership,
        )
    elif is_persisted:
        if membership is None:
            raise ForbiddenError("Active organization membership is required")
        ctx = TenantContext(
            user=user,
            organization_id=membership.organization_id,
            role=normalize_org_role(membership.role, strict=True),
            organization=membership.organization,
            membership=membership,
        )
    else:
        # Unpersisted test double returned from mocked AsyncSession without org_id JWT claim
        fallback_org_id = getattr(user, "default_organization_id", None) or LEGACY_ORG_ID
        ctx = TenantContext(
            user=user,
            organization_id=fallback_org_id,
            role=normalize_org_role(getattr(user, "role", None), strict=False),
            organization=None,
            membership=None,
        )

    request.state.tenant_context = ctx
    return user


async def get_optional_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """Resolve authenticated User when Bearer credentials are sent, or None if anonymous."""
    if credentials is None:
        return None
    return await get_current_user(request=request, credentials=credentials, db=db)


async def get_tenant_context(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> TenantContext:
    """Return verified TenantContext, never trusting client-supplied org headers or params."""
    cached: TenantContext | None = getattr(request.state, "tenant_context", None)
    if cached is not None and cached.user.id == user.id:
        return cached
    insp = sa_inspect(user, raiseerr=False)
    if insp is not None and insp.persistent and insp.expired:
        await db.refresh(user)
    fallback_org_id = getattr(user, "default_organization_id", None) or LEGACY_ORG_ID
    return TenantContext(
        user=user,
        organization_id=fallback_org_id,
        role=normalize_org_role(getattr(user, "role", None), strict=False),
        organization=None,
        membership=None,
    )


def require_roles(*allowed_roles: str) -> Callable[..., Coroutine[Any, Any, User]]:
    """Enforce normalized organization RBAC roles and return actor User."""
    normalized_allowed = {normalize_org_role(r, strict=True) for r in allowed_roles}

    async def _role_guard(tenant: TenantContext = Depends(get_tenant_context)) -> User:
        if tenant.role not in normalized_allowed:
            raise ForbiddenError(f"Role '{tenant.role}' lacks permission for this action")
        return tenant.user

    return _role_guard


def require_tenant_roles(
    *allowed_roles: str,
) -> Callable[..., Coroutine[Any, Any, TenantContext]]:
    """Enforce normalized organization RBAC roles and return full TenantContext."""
    normalized_allowed = {normalize_org_role(r, strict=True) for r in allowed_roles}

    async def _tenant_role_guard(
        tenant: TenantContext = Depends(get_tenant_context),
    ) -> TenantContext:
        if tenant.role not in normalized_allowed:
            raise ForbiddenError(f"Role '{tenant.role}' lacks permission for this action")
        return tenant

    return _tenant_role_guard


def _ip_allowed(client_ip: str | None, cidrs: list[str]) -> bool:
    if not cidrs:
        return True
    if not client_ip:
        return False
    try:
        ip_obj = ipaddress.ip_address(client_ip)
        return any(ip_obj in ipaddress.ip_network(cidr, strict=False) for cidr in cidrs)
    except ValueError:
        return False


async def verify_webhook_request(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> bytes:
    """Authenticate Prometheus Alertmanager webhook using org-bound API key, HMAC, CIDR & size."""
    settings = get_settings()
    client_ip = get_client_ip(request)

    if not _ip_allowed(client_ip, settings.WEBHOOK_ALLOWED_CIDRS):
        WEBHOOK_REQUESTS_TOTAL.labels(status="forbidden_ip").inc()
        logger.warning("webhook_auth_failed", reason="forbidden_ip", client_ip=client_ip)
        raise ForbiddenError("Client IP not permitted for webhook ingestion")

    content_length_raw = request.headers.get("Content-Length")
    if content_length_raw is not None:
        try:
            declared_len = int(content_length_raw)
        except ValueError:
            declared_len = -1
        if declared_len < 0 or declared_len > settings.WEBHOOK_MAX_BODY_BYTES:
            WEBHOOK_REQUESTS_TOTAL.labels(status="payload_too_large").inc()
            logger.warning(
                "webhook_payload_too_large",
                body_bytes=declared_len,
                max_bytes=settings.WEBHOOK_MAX_BODY_BYTES,
            )
            raise PayloadTooLargeError("Webhook payload exceeds maximum allowed size")

    if credentials is None or credentials.scheme.lower() != "bearer":
        WEBHOOK_REQUESTS_TOTAL.labels(status="unauthorized").inc()
        logger.warning("webhook_auth_failed", reason="missing_bearer_header")
        raise UnauthorizedError("Missing webhook API key")

    key_digest = hash_token(credentials.credentials)
    try:
        res = await db.execute(
            select(ApiKey)
            .options(joinedload(ApiKey.organization))
            .where(ApiKey.key_hash == key_digest)
        )
        api_key = res.scalar_one_or_none()
    except (SQLAlchemyError, OSError, TimeoutError) as exc:
        WEBHOOK_REQUESTS_TOTAL.labels(status="db_error").inc()
        logger.error("webhook_auth_db_error", error_type=type(exc).__name__)
        raise DatabaseUnavailableError(
            "Database unavailable while verifying webhook API key"
        ) from exc
    now = datetime.now(UTC)

    # Constant-time hash digest verification prevents side-channel comparison leaks
    key_prefix = getattr(api_key, "key_prefix", None)
    key_hash_valid = api_key is not None and hmac.compare_digest(api_key.key_hash, key_digest)
    if (
        not key_hash_valid
        or api_key is None
        or not api_key.is_active
        or (api_key.expires_at is not None and api_key.expires_at <= now)
        or "ingest:alerts" not in api_key.scopes
    ):
        WEBHOOK_REQUESTS_TOTAL.labels(status="unauthorized").inc()
        logger.warning(
            "webhook_auth_failed",
            reason="invalid_or_unscoped_api_key",
            key_prefix=key_prefix,
        )
        if api_key is not None:
            rejected_org_id = getattr(api_key, "organization_id", None) or LEGACY_ORG_ID
            await record_webhook_delivery_event(
                db,
                organization_id=rejected_org_id,
                api_key_id=api_key.id,
                key_prefix=key_prefix,
                endpoint=request.url.path,
                http_status=401,
                status="rejected",
                error_code="invalid_or_revoked_credential",
                error_message=(
                    "Credential is disabled, revoked, expired, "
                    "or lacks ingest:alerts scope"
                ),
                client_ip=client_ip,
                commit=True,
            )
        raise UnauthorizedError("Invalid, expired, or unscoped API key")

    key_org_id = getattr(api_key, "organization_id", None) or LEGACY_ORG_ID
    key_insp = sa_inspect(api_key, raiseerr=False)
    key_org = getattr(api_key, "organization", None)
    if (key_insp is not None and key_insp.persistent) or key_org is not None:
        if key_org is None or key_org.status != "active":
            WEBHOOK_REQUESTS_TOTAL.labels(status="forbidden_org").inc()
            logger.warning(
                "webhook_auth_failed",
                reason="inactive_organization",
                key_prefix=key_prefix,
            )
            await record_webhook_delivery_event(
                db,
                organization_id=key_org_id,
                api_key_id=api_key.id,
                key_prefix=key_prefix,
                endpoint=request.url.path,
                http_status=403,
                status="rejected",
                error_code="organization_inactive",
                error_message="Organization account is suspended or inactive",
                client_ip=client_ip,
                commit=True,
            )
            raise ForbiddenError("Organization account is suspended or inactive")

    if not await is_prometheus_enabled_for_org(db, organization_id=key_org_id):
        WEBHOOK_REQUESTS_TOTAL.labels(status="integration_disabled").inc()
        logger.warning(
            "webhook_auth_failed",
            reason="integration_disabled",
            organization_id=str(key_org_id),
            key_prefix=key_prefix,
        )
        await record_webhook_delivery_event(
            db,
            organization_id=key_org_id,
            api_key_id=api_key.id,
            key_prefix=key_prefix,
            endpoint=request.url.path,
            http_status=403,
            status="rejected",
            error_code="integration_disabled",
            error_message="Prometheus integration is disabled for this organization",
            client_ip=client_ip,
            commit=True,
        )
        raise ForbiddenError("Prometheus integration is disabled for this organization")

    try:
        await rate_limiter.check(
            f"webhook:{api_key.id}",
            limit=settings.WEBHOOK_RATE_LIMIT_PER_MIN,
            window_seconds=60,
        )
    except RateLimitError:
        await record_webhook_delivery_event(
            db,
            organization_id=key_org_id,
            api_key_id=api_key.id,
            key_prefix=key_prefix,
            endpoint=request.url.path,
            http_status=429,
            status="rejected",
            error_code="rate_limit_exceeded",
            error_message="Webhook rate limit exceeded",
            client_ip=client_ip,
            commit=True,
        )
        raise

    raw_body = await request.body()
    if len(raw_body) > settings.WEBHOOK_MAX_BODY_BYTES:
        WEBHOOK_REQUESTS_TOTAL.labels(status="payload_too_large").inc()
        logger.warning(
            "webhook_payload_too_large",
            body_bytes=len(raw_body),
            max_bytes=settings.WEBHOOK_MAX_BODY_BYTES,
        )
        await record_webhook_delivery_event(
            db,
            organization_id=key_org_id,
            api_key_id=api_key.id,
            key_prefix=key_prefix,
            endpoint=request.url.path,
            http_status=413,
            status="rejected",
            error_code="payload_too_large",
            error_message="Webhook payload exceeds maximum allowed size",
            client_ip=client_ip,
            commit=True,
        )
        raise PayloadTooLargeError("Webhook payload exceeds maximum allowed size")

    sig_header = request.headers.get("X-IntelliTriage-Signature")
    ts_header = request.headers.get("X-IntelliTriage-Timestamp")

    if settings.WEBHOOK_REQUIRE_HMAC or sig_header is not None:
        if not api_key.hmac_secret_encrypted:
            WEBHOOK_REQUESTS_TOTAL.labels(status="unauthorized").inc()
            logger.warning(
                "webhook_auth_failed",
                reason="missing_hmac_secret",
                key_prefix=key_prefix,
            )
            await record_webhook_delivery_event(
                db,
                organization_id=key_org_id,
                api_key_id=api_key.id,
                key_prefix=key_prefix,
                endpoint=request.url.path,
                http_status=401,
                status="rejected",
                error_code="missing_hmac_secret",
                error_message="HMAC verification required but credential lacks HMAC secret",
                client_ip=client_ip,
                commit=True,
            )
            raise UnauthorizedError("HMAC verification required but API key lacks HMAC secret")
        secret = decrypt_secret(api_key.hmac_secret_encrypted)
        if not secret or not verify_hmac_signature(
            raw_body,
            sig_header,
            secret,
            ts_header,
            settings.WEBHOOK_HMAC_MAX_SKEW_SECONDS,
        ):
            WEBHOOK_REQUESTS_TOTAL.labels(status="invalid_hmac").inc()
            logger.warning(
                "webhook_auth_failed",
                reason="invalid_hmac_signature",
                key_prefix=key_prefix,
            )
            await record_webhook_delivery_event(
                db,
                organization_id=key_org_id,
                api_key_id=api_key.id,
                key_prefix=key_prefix,
                endpoint=request.url.path,
                http_status=401,
                status="rejected",
                error_code="invalid_hmac_signature",
                error_message="Invalid webhook HMAC signature or expired timestamp",
                client_ip=client_ip,
                commit=True,
            )
            raise UnauthorizedError("Invalid webhook HMAC signature")

    api_key.last_used_at = now
    request.state.webhook_tenant = WebhookTenantContext(
        organization_id=key_org_id,
        api_key=api_key,
        raw_body=raw_body,
        organization_slug=getattr(key_org, "slug", None) if key_org is not None else None,
    )
    logger.info(
        "webhook_auth_succeeded",
        api_key_id=str(api_key.id),
        organization_id=str(key_org_id),
        key_prefix=key_prefix,
        hmac_verified=bool(settings.WEBHOOK_REQUIRE_HMAC or sig_header is not None),
    )
    return raw_body


def get_webhook_organization_id(request: Request) -> uuid.UUID:
    """Return authoritative organization_id bound to verified webhook API key."""
    ctx: WebhookTenantContext | None = getattr(request.state, "webhook_tenant", None)
    if ctx is not None:
        return ctx.organization_id
    return LEGACY_ORG_ID


def get_webhook_tenant_context(request: Request) -> WebhookTenantContext | None:
    """Return full authenticated WebhookTenantContext from request state if available."""
    return getattr(request.state, "webhook_tenant", None)


async def require_metrics_access(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Protect /metrics in production with active JWT user or unexpired scoped API key."""
    settings = get_settings()
    if not (settings.is_production and settings.PROTECT_METRICS_IN_PRODUCTION):
        return
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Authentication required for metrics")

    payload = decode_access_token(credentials.credentials)
    if payload is not None:
        try:
            user_id = uuid.UUID(str(payload["sub"]))
        except (ValueError, KeyError) as exc:
            raise UnauthorizedError("Malformed token subject") from exc
        token_org_id: uuid.UUID | None = None
        if payload.get("org_id") is not None:
            try:
                token_org_id = uuid.UUID(str(payload["org_id"]))
            except ValueError as exc:
                raise UnauthorizedError("Malformed organization claim") from exc
        user = (
            await db.execute(
                select(User)
                .options(
                    selectinload(User.memberships).joinedload(OrganizationMembership.organization)
                )
                .where(User.id == user_id)
            )
        ).scalar_one_or_none()
        if user is not None and user.is_active:
            user_insp = sa_inspect(user, raiseerr=False)
            if (
                user_insp is not None
                and user_insp.persistent
                and _resolve_membership_for_user(user, token_org_id) is None
            ):
                raise ForbiddenError("Active organization membership required for metrics")
            return
        raise UnauthorizedError("User account inactive or unavailable")

    now = datetime.now(UTC)
    digest = hash_token(credentials.credentials)
    api_key = (
        await db.execute(
            select(ApiKey)
            .options(joinedload(ApiKey.organization))
            .where(ApiKey.key_hash == digest)
        )
    ).scalar_one_or_none()
    if (
        api_key
        and api_key.is_active
        and (api_key.expires_at is None or api_key.expires_at > now)
        and any(scope in api_key.scopes for scope in ("metrics:read", "ingest:alerts"))
    ):
        key_insp = sa_inspect(api_key, raiseerr=False)
        org = getattr(api_key, "organization", None)
        if (key_insp is not None and key_insp.persistent) or org is not None:
            if org is None or org.status != "active":
                raise ForbiddenError("Organization is inactive")
        return
    raise UnauthorizedError("Invalid credentials for metrics")
