"""Shared async Redis client factory, safe failure helpers, and DSN redaction."""

import asyncio
from urllib.parse import urlsplit, urlunsplit

import redis.asyncio as redis_async
import structlog

from app.core.config import get_settings

logger = structlog.get_logger(__name__)

_redis_url_override: str | None = None
_cached_client: redis_async.Redis | None = None
_cached_url: str | None = None
_cached_loop_id: int | None = None


def redact_redis_url(url: str) -> str:
    """Strip credentials from a Redis DSN before logging or surfacing diagnostics."""
    try:
        parts = urlsplit(url)
        if "@" not in parts.netloc:
            return url
        _creds, host_part = parts.netloc.rsplit("@", 1)
        redacted_netloc = f"***:***@{host_part}"
        return urlunsplit((parts.scheme, redacted_netloc, parts.path, parts.query, parts.fragment))
    except Exception:
        return "redis://***"


def set_redis_url_override(url: str | None) -> str | None:
    """Override active REDIS_URL for isolated integration/unit tests and return prior value."""
    global _redis_url_override, _cached_client, _cached_url, _cached_loop_id
    previous = _redis_url_override
    _redis_url_override = url
    _cached_client = None
    _cached_url = None
    _cached_loop_id = None
    return previous


def get_configured_redis_url() -> str:
    """Return active stripped REDIS_URL (honoring test overrides cleanly)."""
    if _redis_url_override is not None:
        return _redis_url_override.strip()
    return get_settings().REDIS_URL.strip()


def is_redis_configured() -> bool:
    """Return True when shared Redis storage is configured."""
    return bool(get_configured_redis_url())


def get_redis_client() -> redis_async.Redis | None:
    """Return a loop-local async Redis client when REDIS_URL is configured, else None."""
    global _cached_client, _cached_url, _cached_loop_id

    url = get_configured_redis_url()
    if not url:
        return None

    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = None

    if (
        _cached_client is not None
        and _cached_url == url
        and _cached_loop_id == loop_id
    ):
        return _cached_client

    settings = get_settings()
    client = redis_async.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=settings.REDIS_CONNECT_TIMEOUT_SECONDS,
        socket_timeout=settings.REDIS_OPERATION_TIMEOUT_SECONDS,
        retry_on_timeout=False,
        health_check_interval=30,
        max_connections=50,
    )
    _cached_client = client
    _cached_url = url
    _cached_loop_id = loop_id
    return client


async def ping_redis() -> bool:
    """Check shared Redis connectivity within bounded socket timeout."""
    client = get_redis_client()
    if client is None:
        return False
    res = await client.ping()
    return bool(res)


async def close_redis_client() -> None:
    """Close cached async Redis connections cleanly on shutdown."""
    global _cached_client, _cached_url, _cached_loop_id
    client = _cached_client
    _cached_client = None
    _cached_url = None
    _cached_loop_id = None
    if client is not None:
        try:
            await client.aclose()
        except Exception as exc:
            logger.debug("redis_close_ignored", error_type=type(exc).__name__)
