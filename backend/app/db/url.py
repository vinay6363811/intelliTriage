"""Shared asyncpg database URL and TLS connection argument normalization helpers."""

import ssl
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def _build_ssl_option(sslmode: str | None) -> Any | None:
    if not sslmode:
        return None
    mode = sslmode.strip().lower()
    if mode == "disable":
        return False
    if mode in {"allow", "prefer", "require"}:
        return "require"
    if mode in {"verify-ca", "verify-full"}:
        return ssl.create_default_context()
    return "require"


def normalize_asyncpg_target(
    raw_url: str,
    *,
    for_sqlalchemy: bool,
    connect_timeout: int = 5,
    command_timeout: int = 15,
) -> tuple[str, dict[str, Any]]:
    """Normalize Postgres DSN schemes and strip libpq-only SSL params for asyncpg."""
    normalized = raw_url.strip()
    if for_sqlalchemy:
        if normalized.startswith("postgres://"):
            normalized = normalized.replace("postgres://", "postgresql+asyncpg://", 1)
        elif normalized.startswith("postgresql://"):
            normalized = normalized.replace("postgresql://", "postgresql+asyncpg://", 1)
    else:
        if normalized.startswith("postgresql+asyncpg://"):
            normalized = normalized.replace("postgresql+asyncpg://", "postgresql://", 1)
        elif normalized.startswith("postgres://"):
            normalized = normalized.replace("postgres://", "postgresql://", 1)

    parsed = urlsplit(normalized)
    raw_params = parse_qsl(parsed.query, keep_blank_values=True)
    kept_params: list[tuple[str, str]] = []
    sslmode_val: str | None = None
    ssl_param_val: str | None = None

    for key, val in raw_params:
        lower_key = key.lower()
        if lower_key == "sslmode":
            sslmode_val = val
        elif lower_key == "ssl":
            ssl_param_val = val
        elif lower_key == "channel_binding":
            # libpq channel_binding is unsupported by asyncpg connect()
            continue
        else:
            kept_params.append((key, val))

    clean_url = urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(kept_params), parsed.fragment)
    )

    connect_args: dict[str, Any] = {
        "timeout": connect_timeout,
    }
    if for_sqlalchemy:
        connect_args["command_timeout"] = command_timeout

    ssl_opt = _build_ssl_option(sslmode_val or ssl_param_val)
    if ssl_opt is not None:
        connect_args["ssl"] = ssl_opt

    return clean_url, connect_args
