"""Add idempotent_replay tracking and tenant ingestion telemetry indexes.

Revision ID: 0010_phase_f_ingestion_telemetry
Revises: 0009_integration_portal
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010_phase_f_ingestion_telemetry"
down_revision: str | None = "0009_integration_portal"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "integration_delivery_logs",
        sa.Column(
            "idempotent_replay",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_integration_delivery_logs_org_status_created",
        "integration_delivery_logs",
        ["organization_id", "status", "created_at"],
    )
    op.create_index(
        "ix_alerts_org_source_status",
        "alerts",
        ["organization_id", "source", "status"],
    )


def downgrade() -> None:
    op.drop_index("ix_alerts_org_source_status", table_name="alerts")
    op.drop_index(
        "ix_integration_delivery_logs_org_status_created",
        table_name="integration_delivery_logs",
    )
    op.drop_column("integration_delivery_logs", "idempotent_replay")
