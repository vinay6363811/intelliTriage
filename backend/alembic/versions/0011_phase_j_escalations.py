"""Add escalation step uniqueness/timing constraints and partial escalation due index.

Revision ID: 0011_phase_j_escalations
Revises: 0010_phase_f_ingestion_telemetry
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0011_phase_j_escalations"
down_revision: str | None = "0010_phase_f_ingestion_telemetry"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_escalation_steps_policy_order",
        "escalation_steps",
        ["policy_id", "step_order"],
    )
    op.create_check_constraint(
        "valid_escalation_step_timing",
        "escalation_steps",
        "step_order >= 1 AND delay_minutes >= 0",
    )
    op.create_index(
        "ix_incidents_escalation_due",
        "incidents",
        ["status", "next_escalation_at"],
        postgresql_where=sa.text("status = 'triggered' AND next_escalation_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_incidents_escalation_due", table_name="incidents")
    op.drop_constraint("valid_escalation_step_timing", "escalation_steps", type_="check")
    op.drop_constraint(
        "uq_escalation_steps_policy_order",
        "escalation_steps",
        type_="unique",
    )
