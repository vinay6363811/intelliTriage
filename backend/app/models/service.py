"""Service catalog and escalation policy models."""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class EscalationPolicy(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Defines multi-step escalation delays for unacknowledged incidents."""

    __tablename__ = "escalation_policies"

    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    steps: Mapped[list["EscalationStep"]] = relationship(
        back_populates="policy",
        cascade="all, delete-orphan",
        order_by="EscalationStep.step_order",
    )


class EscalationStep(Base, UUIDPrimaryKeyMixin):
    """Single step within an escalation policy."""

    __tablename__ = "escalation_steps"
    __table_args__ = (
        CheckConstraint(
            "target_type IN ('user', 'team', 'all_responders')",
            name="valid_escalation_target",
        ),
    )

    policy_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("escalation_policies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    delay_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False, default="all_responders")
    target_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)

    policy: Mapped["EscalationPolicy"] = relationship(back_populates="steps")


class Service(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Logical microservice or infrastructure component monitored by Prometheus."""

    __tablename__ = "services"
    __table_args__ = (
        CheckConstraint("default_severity IN ('P1', 'P2', 'P3', 'P4')", name="valid_default_sev"),
    )

    slug: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    owner_team_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("teams.id", ondelete="SET NULL"),
        nullable=True,
    )
    escalation_policy_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("escalation_policies.id", ondelete="SET NULL"),
        nullable=True,
    )
    default_severity: Mapped[str] = mapped_column(String(8), nullable=False, default="P3")


class ServiceDependency(Base, UUIDPrimaryKeyMixin):
    """Directed dependency edge used to correlate cascading multi-service outages."""

    __tablename__ = "service_dependencies"
    __table_args__ = (
        UniqueConstraint("service_id", "depends_on_service_id", name="uq_service_dep_edge"),
        CheckConstraint("dependency_type IN ('hard', 'soft')", name="valid_dep_type"),
    )

    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("services.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    depends_on_service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("services.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    dependency_type: Mapped[str] = mapped_column(String(16), nullable=False, default="hard")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
