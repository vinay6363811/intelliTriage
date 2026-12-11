"""Background worker supervisor for auto-resolve grace periods and maintenance cleanup."""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.event_bus import event_bus
from app.db.session import get_session_factory
from app.models.alert import AlertEvent
from app.models.incident import Incident, IncidentTimeline
from app.services.escalation_service import (
    dispatch_escalation_notifications,
    execute_due_escalations,
)
from app.services.notification_service import dispatch_push_for_incident_background
from app.services.slack_service import dispatch_slack_for_incident_background

logger = structlog.get_logger(__name__)


class BackgroundSupervisor:
    """Runs periodic async maintenance tasks inside FastAPI lifespan."""

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def run_once(self) -> None:
        """Execute one sweep of auto-resolve grace transitions and retention pruning."""
        settings = get_settings()
        factory = get_session_factory()
        now = datetime.now(UTC)

        async with factory() as db:
            # 1. Auto-resolve incidents whose grace window has elapsed with 0 firing alerts
            due_res = await db.execute(
                select(Incident)
                .where(Incident.auto_resolve_enabled.is_(True))
                .where(Incident.firing_alert_count == 0)
                .where(Incident.auto_resolve_at.is_not(None))
                .where(Incident.auto_resolve_at <= now)
                .where(Incident.status.in_(["triggered", "acknowledged", "investigating"]))
                .with_for_update(skip_locked=True)
            )
            due_incidents = list(due_res.scalars().all())
            for inc in due_incidents:
                inc.status = "resolved"
                inc.resolved_at = now
                inc.auto_resolve_at = None
                db.add(
                    IncidentTimeline(
                        organization_id=inc.organization_id,
                        incident_id=inc.id,
                        actor_type="system",
                        action="auto_resolved",
                        details={"reason": "Auto-resolved after all Prometheus alerts cleared"},
                    )
                )
                await event_bus.publish_in_tx(
                    db,
                    "incident.resolved",
                    {
                        "id": str(inc.id),
                        "incident_id": str(inc.id),
                        "organization_id": str(inc.organization_id),
                        "status": "resolved",
                        "severity": inc.severity,
                        "service_id": str(inc.service_id) if inc.service_id else None,
                        "auto_resolved": True,
                    },
                )
                if inc.service_id is not None:
                    await event_bus.publish_in_tx(
                        db,
                        "service.health.updated",
                        {
                            "service_id": str(inc.service_id),
                            "incident_id": str(inc.id),
                            "organization_id": str(inc.organization_id),
                            "severity": inc.severity,
                            "status": "resolved",
                        },
                    )

            # 2. Execute timed escalation steps for unacknowledged triggered incidents
            escalation_dispatches = await execute_due_escalations(db, now=now)

            # 3. Prune old alert_events beyond retention window
            cutoff = now - timedelta(days=settings.ALERT_EVENTS_RETENTION_DAYS)
            await db.execute(delete(AlertEvent).where(AlertEvent.received_at < cutoff))
            await db.commit()

        for inc in due_incidents:
            await dispatch_slack_for_incident_background(inc.id, "resolved")
            await dispatch_push_for_incident_background(inc.id, "resolved")

        await dispatch_escalation_notifications(escalation_dispatches)

    async def _run_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("supervisor_sweep_failed", error=str(exc))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=15.0)
            except TimeoutError:
                pass


supervisor = BackgroundSupervisor()
