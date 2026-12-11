"""PostgreSQL LISTEN/NOTIFY event bus for multi-worker real-time fan-out."""

import asyncio
import contextlib
import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import asyncpg
import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.url import normalize_asyncpg_target

logger = structlog.get_logger(__name__)

CHANNEL_NAME = "intellitriage_events"
EventCallback = Callable[[dict[str, Any]], Awaitable[None]]


def _to_asyncpg_dsn(sqlalchemy_url: str) -> str:
    return sqlalchemy_url.replace("postgresql+asyncpg://", "postgresql://", 1)


class PostgresEventBus:
    """Broadcasts committed domain events across FastAPI workers via pg_notify."""

    def __init__(self) -> None:
        self._callbacks: list[EventCallback] = []
        self._listener_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._connected_event = asyncio.Event()
        self._connected = False
        self._dsn_override: str | None = None

    @property
    def is_connected(self) -> bool:
        return self._connected

    def set_dsn_override(self, dsn: str | None) -> str | None:
        """Override the LISTEN DSN (for isolated tests) and return the prior value."""
        previous = self._dsn_override
        self._dsn_override = dsn
        return previous

    def _resolve_listen_dsn(self) -> str:
        """Return normalized asyncpg DSN for test inspection and LISTEN connections."""
        dsn, _ = self._resolve_listen_target()
        return dsn

    def _resolve_listen_target(self) -> tuple[str, dict[str, Any]]:
        """Use explicit test override when configured, otherwise production DATABASE_URL."""
        settings = get_settings()
        return normalize_asyncpg_target(
            self._dsn_override or settings.DATABASE_URL,
            for_sqlalchemy=False,
            connect_timeout=settings.DB_CONNECT_TIMEOUT_SECONDS,
        )

    def subscribe(self, callback: EventCallback) -> None:
        """Register an async listener invoked on each incoming event payload."""
        self._callbacks.append(callback)

    async def publish_in_tx(
        self,
        db: AsyncSession,
        event_type: str,
        payload: dict[str, Any],
    ) -> None:
        """Schedule pg_notify inside the active SQLAlchemy transaction.

        PostgreSQL guarantees notifications emitted via pg_notify are delivered
        to LISTEN clients strictly after the transaction commits (and dropped on rollback).
        """
        event_id = str(uuid.uuid4())
        envelope = {
            "event_id": event_id,
            "type": event_type,
            "timestamp": datetime.now(UTC).isoformat(),
            "payload": payload,
        }
        serialized = json.dumps(envelope, default=str)
        if len(serialized.encode("utf-8")) > 7500:
            # Keep pg_notify well below PostgreSQL's 8000-byte payload limit
            slim_envelope = {
                "event_id": event_id,
                "type": event_type,
                "timestamp": envelope["timestamp"],
                "payload": {
                    "id": payload.get("id") or payload.get("incident_id"),
                    "incident_id": payload.get("incident_id"),
                    "truncated": True,
                },
            }
            serialized = json.dumps(slim_envelope, default=str)

        await db.execute(
            text("SELECT pg_notify(:channel, :payload)"),
            {"channel": CHANNEL_NAME, "payload": serialized},
        )

    async def emit_local(self, envelope: dict[str, Any]) -> None:
        """Dispatch an event directly to local subscribers (used by listener & tests)."""
        for callback in list(self._callbacks):
            try:
                await callback(envelope)
            except Exception:
                logger.exception("event_bus_callback_failed", event_type=envelope.get("type"))

    async def start(self) -> None:
        """Start background LISTEN loop with automatic exponential backoff reconnect."""
        if self._listener_task is not None:
            return
        self._stop_event = asyncio.Event()
        self._connected_event = asyncio.Event()
        self._connected = False
        self._listener_task = asyncio.create_task(self._listen_loop())

    async def wait_connected(self) -> bool:
        """Wait until the LISTEN connection is subscribed on PostgreSQL."""
        if self._connected:
            return True
        await self._connected_event.wait()
        return self._connected

    async def stop(self) -> None:
        """Terminate background LISTEN loop cleanly."""
        self._stop_event.set()
        if self._listener_task is not None:
            self._listener_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listener_task
            self._listener_task = None
        self._connected = False
        self._connected_event.clear()

    async def _listen_loop(self) -> None:
        dsn, connect_args = self._resolve_listen_target()
        backoff = 1.0

        while not self._stop_event.is_set():
            conn: asyncpg.Connection | None = None
            try:
                conn = await asyncpg.connect(dsn, **connect_args)
                loop = asyncio.get_running_loop()

                def _on_notify(
                    _connection: asyncpg.Connection,
                    _pid: int,
                    _channel: str,
                    raw_payload: str,
                    active_loop: asyncio.AbstractEventLoop = loop,
                ) -> None:
                    try:
                        data = json.loads(raw_payload)
                        active_loop.create_task(self.emit_local(data))
                    except json.JSONDecodeError:
                        logger.warning("event_bus_invalid_json", raw=raw_payload[:200])

                await conn.add_listener(CHANNEL_NAME, _on_notify)
                self._connected = True
                self._connected_event.set()
                backoff = 1.0
                logger.info("event_bus_listening", channel=CHANNEL_NAME)

                while not self._stop_event.is_set():
                    await asyncio.sleep(5.0)
                    await conn.execute("SELECT 1")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._connected = False
                self._connected_event.clear()
                logger.warning("event_bus_disconnected", error=str(exc), retry_in=backoff)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except TimeoutError:
                    pass
                backoff = min(backoff * 2.0, 15.0)
            finally:
                self._connected = False
                self._connected_event.clear()
                if conn is not None:
                    with contextlib.suppress(Exception):
                        await conn.close()


event_bus = PostgresEventBus()
