"""Add notification preferences columns to push_subscriptions.

Revision ID: 0005_push_preferences
Revises: 0004_integrations_and_slack
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_push_preferences"
down_revision: str | Sequence[str] | None = "0004_integrations_and_slack"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "push_subscriptions",
        sa.Column("min_severity", sa.String(length=8), nullable=False, server_default="P2"),
    )
    op.add_column(
        "push_subscriptions",
        sa.Column(
            "notify_on_resolved",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.create_check_constraint(
        "valid_push_min_sev",
        "push_subscriptions",
        "min_severity IN ('P1', 'P2', 'P3', 'P4')",
    )


def downgrade() -> None:
    op.drop_constraint("valid_push_min_sev", "push_subscriptions", type_="check")
    op.drop_column("push_subscriptions", "notify_on_resolved")
    op.drop_column("push_subscriptions", "min_severity")
