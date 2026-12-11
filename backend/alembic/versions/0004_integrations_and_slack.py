"""Add integration_configs table and extend notification_logs for Slack dedup.

Revision ID: 0004_integrations_and_slack
Revises: 0003_correlation_deps
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_integrations_and_slack"
down_revision: str | Sequence[str] | None = "0003_correlation_deps"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("notification_logs", sa.Column("dedup_tag", sa.String(length=128), nullable=True))
    op.create_index("ix_notification_logs_dedup_tag", "notification_logs", ["dedup_tag"])

    op.drop_constraint("valid_notif_chan", "notification_logs", type_="check")
    op.create_check_constraint(
        "valid_notif_chan",
        "notification_logs",
        "channel IN ('websocket', 'webpush', 'webhook', 'slack')",
    )

    op.drop_constraint(
        "valid_notif_status", "notification_logs", type_="check"
    )
    op.create_check_constraint(
        "valid_notif_status",
        "notification_logs",
        "status IN ('pending', 'sent', 'failed', 'retrying', 'simulated')",
    )

    op.create_table(
        "integration_configs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("webhook_url_encrypted", sa.Text(), nullable=True),
        sa.Column("channel_name", sa.String(length=128), nullable=True),
        sa.Column("min_severity", sa.String(length=8), nullable=False, server_default="P2"),
        sa.Column(
            "extra_config",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("provider", name="uq_integration_configs_provider"),
    )


def downgrade() -> None:
    op.drop_table("integration_configs")
    op.drop_constraint(
        "valid_notif_status", "notification_logs", type_="check"
    )
    op.create_check_constraint(
        "valid_notif_status",
        "notification_logs",
        "status IN ('pending', 'sent', 'failed', 'retrying')",
    )
    op.drop_constraint("valid_notif_chan", "notification_logs", type_="check")
    op.create_check_constraint(
        "valid_notif_chan",
        "notification_logs",
        "channel IN ('websocket', 'webpush', 'webhook')",
    )
    op.drop_index("ix_notification_logs_dedup_tag", table_name="notification_logs")
    op.drop_column("notification_logs", "dedup_tag")
