"""Structured logging configuration with request correlation context & secret redaction."""

import logging
import re
import sys
from collections.abc import MutableMapping
from contextvars import ContextVar
from typing import Any

import structlog

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")

_SENSITIVE_KEY_PARTS = (
    "password",
    "secret",
    "token",
    "authorization",
    "cookie",
    "api_key",
    "webhook_url",
    "dsn",
    "database_url",
    "redis_url",
    "private_key",
    "hmac",
)
_DSN_CRED_RE = re.compile(
    r"((?:postgres(?:ql)?(?:\+asyncpg)?|rediss?)://[^:/@\s]*:)([^@\s]+)(@)"
)


def _redact_value(val: Any) -> Any:
    if isinstance(val, str):
        return _DSN_CRED_RE.sub(r"\1[REDACTED]\3", val)
    if isinstance(val, dict):
        return _redact_mapping(val)
    if isinstance(val, list):
        return [_redact_value(item) for item in val]
    return val


def _redact_mapping(mapping: MutableMapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in mapping.items():
        lower = str(k).lower()
        if any(part in lower for part in _SENSITIVE_KEY_PARTS):
            out[k] = "[REDACTED]"
        else:
            out[k] = _redact_value(v)
    return out


def _redact_sensitive_processor(
    _logger: object,
    _method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    for k in list(event_dict.keys()):
        lower = str(k).lower()
        if any(part in lower for part in _SENSITIVE_KEY_PARTS):
            event_dict[k] = "[REDACTED]"
        else:
            event_dict[k] = _redact_value(event_dict[k])
    return event_dict


def _add_request_id(
    _logger: object,
    _method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    req_id = request_id_ctx.get("-")
    if req_id != "-":
        event_dict["request_id"] = req_id
    return event_dict


def configure_logging(log_level: str = "INFO", json_logs: bool = True) -> None:
    """Configure structlog and stdlib root logger."""
    level = getattr(logging, log_level.upper(), logging.INFO)

    processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        _add_request_id,
        _redact_sensitive_processor,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    if json_logs:
        processors.append(structlog.processors.JSONRenderer())
    else:
        processors.append(structlog.dev.ConsoleRenderer())

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=level,
        force=True,
    )
