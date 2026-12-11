"""Incident, correlation rule, and incident timeline models."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.organization import LEGACY_ORG_ID

if TYPE_CHECKING:
    from app.models.alert import Alert


class CorrelationRule(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Priority-ordered rule defining how alerts group into incidents."""

    __tablename__ = "correlation_rules"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_correlation_rules_org_name"),
        CheckConstraint(
            "severity_override IS NULL OR severity_override IN ('P1', 'P2', 'P3', 'P4')",
            name="valid_severity_override",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        default=LEGACY_ORG_ID,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100, index=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    match_labels: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    group_by_keys: Mapped[list[str]] = mapped_column(ARRAY(String(64)), nullable=False)
    time_window_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=1800)
    target_service_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("services.id", ondelete="SET NULL"),
        nullable=True,
    )
    severity_override: Mapped[str | None] = mapped_column(String(8), nullable=True)


class Incident(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Correlated operational incident grouping one or more Prometheus alerts."""

    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint(
            "status IN ('triggered', 'acknowledged', 'investigating', 'resolved', 'suppressed')",
            name="valid_incident_status",
        ),
        CheckConstraint("severity IN ('P1', 'P2', 'P3', 'P4')", name="valid_incident_severity"),
        Index(
            "ix_incidents_corr_lookup",
            "correlation_key",
            "status",
            text("last_alert_at DESC"),
        ),
        Index(
            "ix_incidents_queue_feed",
            "status",
            "severity",
            text("last_alert_at DESC"),
        ),
        Index(
            "ix_incidents_org_corr_lookup",
            "organization_id",
            "correlation_key",
            "status",
            text("last_alert_at DESC"),
        ),
        Index(
            "ix_incidents_org_queue_feed",
            "organization_id",
            "status",
            "severity",
            text("last_alert_at DESC"),
        ),
        Index(
            "ix_incidents_escalation_due",
            "status",
            "next_escalation_at",
            postgresql_where=text("status = 'triggered' AND next_escalation_at IS NOT NULL"),
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        default=LEGACY_ORG_ID,
        index=True,
    )
    incident_number: Mapped[int] = mapped_column(
        BigInteger,
        Identity(always=True, start=1001),
        unique=True,
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_key: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="triggered")
    severity: Mapped[str] = mapped_column(String(8), nullable=False, default="P3")
    priority_score: Mapped[int] = mapped_column(Integer, nullable=False, default=50)

    service_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("services.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    assigned_to: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    acknowledged_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    alert_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    firing_alert_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    first_triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    last_alert_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_resolve_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    auto_resolve_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    escalation_step: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_escalation_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=dict,
    )

    alerts: Mapped[list["Alert"]] = relationship(
        back_populates="incident",
        order_by="Alert.last_seen_at.desc()",
    )
    timeline_entries: Mapped[list["IncidentTimeline"]] = relationship(
        back_populates="incident",
        cascade="all, delete-orphan",
        order_by="IncidentTimeline.created_at.asc()",
    )


class IncidentTimeline(Base, UUIDPrimaryKeyMixin):
    """Immutable chronological audit & comment stream for an incident."""

    __tablename__ = "incident_timeline"
    __table_args__ = (
        CheckConstraint("actor_type IN ('user', 'system', 'prometheus')", name="valid_actor_type"),
        Index("ix_incident_timeline_inc_created", "incident_id", "created_at"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        default=LEGACY_ORG_ID,
        index=True,
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False, default="system")
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    incident: Mapped["Incident"] = relationship(back_populates="timeline_entries")


class IncidentAlert(Base):
    """Relational link table recording why each alert was correlated to an incident."""

    __tablename__ = "incident_alerts"

    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("incidents.id", ondelete="CASCADE"),
        primary_key=True,
    )
    alert_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("alerts.id", ondelete="CASCADE"),
        primary_key=True,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        default=LEGACY_ORG_ID,
        index=True,
    )
    correlation_reason: Mapped[str] = mapped_column(String(255), nullable=False)
    correlation_score: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    linked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
