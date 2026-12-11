"""Add service_dependencies, incident_alerts, and time-windowed correlation indexes.

Revision ID: 0003_correlation_deps
Revises: 0002_webhook_deliveries
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_correlation_deps"
down_revision: str | Sequence[str] | None = "0002_webhook_deliveries"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "service_dependencies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("service_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("depends_on_service_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dependency_type", sa.String(length=16), nullable=False, server_default="hard"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["service_id"], ["services.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["depends_on_service_id"], ["services.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("service_id", "depends_on_service_id", name="uq_service_dep_edge"),
        sa.CheckConstraint("dependency_type IN ('hard', 'soft')", name="valid_dep_type"),
    )
    op.create_index("ix_service_dependencies_service_id", "service_dependencies", ["service_id"])
    op.create_index(
        "ix_service_dependencies_depends_on_service_id",
        "service_dependencies",
        ["depends_on_service_id"],
    )

    op.create_table(
        "incident_alerts",
        sa.Column("incident_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("alert_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("correlation_reason", sa.String(length=255), nullable=False),
        sa.Column("correlation_score", sa.Integer(), nullable=False, server_default="100"),
        sa.Column(
            "linked_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["incident_id"], ["incidents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["alert_id"], ["alerts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("incident_id", "alert_id"),
    )

    # Allow separate incidents for the same correlation_key once outside the time window
    op.drop_index("uq_incidents_active_correlation_key", table_name="incidents")
    op.create_index(
        "ix_incidents_corr_lookup",
        "incidents",
        ["correlation_key", "status", sa.text("last_alert_at DESC")],
    )

    # Allow 'expired' status on alerts whose dedup window elapsed
    op.drop_constraint("valid_alert_status", "alerts", type_="check")
    op.create_check_constraint(
        "valid_alert_status",
        "alerts",
        "status IN ('firing', 'resolved', 'suppressed', 'expired')",
    )


def downgrade() -> None:
    op.drop_constraint("valid_alert_status", "alerts", type_="check")
    op.create_check_constraint(
        "valid_alert_status",
        "alerts",
        "status IN ('firing', 'resolved', 'suppressed')",
    )
    op.drop_index("ix_incidents_corr_lookup", table_name="incidents")
    op.create_index(
        "uq_incidents_active_correlation_key",
        "incidents",
        ["correlation_key"],
        unique=True,
        postgresql_where=sa.text("status IN ('triggered', 'acknowledged', 'investigating')"),
    )
    op.drop_table("incident_alerts")
    op.drop_table("service_dependencies")
