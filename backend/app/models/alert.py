"""Alert, alert lifecycle event, and silence matcher models."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.organization import LEGACY_ORG_ID

if TYPE_CHECKING:
    from app.models.incident import Incident


class Alert(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Deduplicated alert entity attached to an incident."""

    __tablename__ = "alerts"
    __table_args__ = (
        CheckConstraint(
            "status IN ('firing', 'resolved', 'suppressed', 'expired')",
            name="valid_alert_status",
        ),
        CheckConstraint(
            "severity IN ('critical', 'high', 'warning', 'info')",
            name="valid_alert_severity",
        ),
        Index(
            "uq_alerts_active_dedup_key",
            "organization_id",
            "dedup_key",
            unique=True,
            postgresql_where=text("status = 'firing'"),
        ),
        Index(
            "ix_alerts_labels_gin",
            "labels",
            postgresql_using="gin",
            postgresql_ops={"labels": "jsonb_path_ops"},
        ),
        Index("ix_alerts_incident_status", "incident_id", "status", text("last_seen_at DESC")),
        Index("ix_alerts_org_last_seen", "organization_id", text("last_seen_at DESC")),
        Index("ix_alerts_org_source_status", "organization_id", "source", "status"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        default=LEGACY_ORG_ID,
        index=True,
    )
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("incidents.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    fingerprint: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    dedup_key: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    alert_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="firing")
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="warning")
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="prometheus")
    labels: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    annotations: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    generator_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    occurrence_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_flapping: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    last_payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)

    incident: Mapped["Incident | None"] = relationship(back_populates="alerts")
    events: Mapped[list["AlertEvent"]] = relationship(
        back_populates="alert",
        cascade="all, delete-orphan",
        order_by="AlertEvent.received_at.desc()",
    )


class AlertEvent(Base, UUIDPrimaryKeyMixin):
    """Immutable log of every incoming webhook decision per alert."""

    __tablename__ = "alert_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('received', 'deduplicated', 'reopened', "
            "'resolved', 'suppressed', 'noop_resolved')",
            name="valid_alert_event_type",
        ),
        Index("ix_alert_events_received_at", text("received_at DESC")),
        Index("ix_alert_events_org_received", "organization_id", text("received_at DESC")),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        default=LEGACY_ORG_ID,
        index=True,
    )
    alert_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("alerts.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("incidents.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    alert: Mapped["Alert | None"] = relationship(back_populates="events")


class SilenceRule(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Time-bounded alert suppression matcher scoped to an organization."""

    __tablename__ = "silence_rules"
    __table_args__ = (
        Index("ix_silence_rules_org_ends", "organization_id", "ends_at"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        default=LEGACY_ORG_ID,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    matchers: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class WebhookDelivery(Base, UUIDPrimaryKeyMixin):
    """Stores organization-scoped HTTP Idempotency-Key responses for safe webhook retries."""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_webhook_deliveries_org_idem",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        default=LEGACY_ORG_ID,
        index=True,
    )
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
