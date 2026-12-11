"""FastAPI dependencies for JWT auth, RBAC enforcement, and webhook verification."""

import hmac
import ipaddress
import uuid
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import (
    DatabaseUnavailableError,
    ForbiddenError,
    PayloadTooLargeError,
    UnauthorizedError,
)
from app.core.metrics import WEBHOOK_REQUESTS_TOTAL
from app.core.rate_limit import rate_limiter
from app.core.security import (
    decode_access_token,
    decrypt_secret,
    hash_token,
    verify_hmac_signature,
)
from app.db.session import get_db
from app.models.notification import ApiKey
from app.models.user import User

logger = structlog.get_logger(__name__)
bearer_scheme = HTTPBearer(auto_error=False)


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


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Validate Bearer JWT access token and load active user."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Missing bearer token")

    payload = decode_access_token(credentials.credentials)
    if payload is None:
        raise UnauthorizedError("Invalid or expired access token")

    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except (ValueError, KeyError) as exc:
        raise UnauthorizedError("Malformed token subject") from exc

    res = await db.execute(select(User).where(User.id == user_id))
    user = res.scalar_one_or_none()
    if user is None or not user.is_active:
        raise UnauthorizedError("User account inactive or unavailable")
    return user


def require_roles(*allowed_roles: str) -> Callable[..., Coroutine[Any, Any, User]]:
    """Enforce RBAC role membership on protected routes."""

    async def _role_guard(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed_roles:
            raise ForbiddenError(f"Role '{user.role}' lacks permission for this action")
        return user

    return _role_guard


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
    """Authenticate Prometheus Alertmanager webhook using API key, optional HMAC, CIDR & size."""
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
        res = await db.execute(select(ApiKey).where(ApiKey.key_hash == key_digest))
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
        raise UnauthorizedError("Invalid, expired, or unscoped API key")

    await rate_limiter.check(
        f"webhook:{api_key.id}",
        limit=settings.WEBHOOK_RATE_LIMIT_PER_MIN,
        window_seconds=60,
    )

    raw_body = await request.body()
    if len(raw_body) > settings.WEBHOOK_MAX_BODY_BYTES:
        WEBHOOK_REQUESTS_TOTAL.labels(status="payload_too_large").inc()
        logger.warning(
            "webhook_payload_too_large",
            body_bytes=len(raw_body),
            max_bytes=settings.WEBHOOK_MAX_BODY_BYTES,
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
            raise UnauthorizedError("Invalid webhook HMAC signature")

    api_key.last_used_at = now
    logger.info(
        "webhook_auth_succeeded",
        api_key_id=str(api_key.id),
        key_prefix=key_prefix,
        hmac_verified=bool(settings.WEBHOOK_REQUIRE_HMAC or sig_header is not None),
    )
    return raw_body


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
        user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        if user is not None and user.is_active:
            return
        raise UnauthorizedError("User account inactive or unavailable")

    now = datetime.now(UTC)
    digest = hash_token(credentials.credentials)
    api_key = (
        await db.execute(select(ApiKey).where(ApiKey.key_hash == digest))
    ).scalar_one_or_none()
    if (
        api_key
        and api_key.is_active
        and (api_key.expires_at is None or api_key.expires_at > now)
        and any(scope in api_key.scopes for scope in ("metrics:read", "ingest:alerts"))
    ):
        return
    raise UnauthorizedError("Invalid credentials for metrics")
