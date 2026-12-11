"""Add credential rotation metadata, integration telemetry, and integration_delivery_logs.

Revision ID: 0009_integration_portal
Revises: 0008_team_invitations
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0009_integration_portal"
down_revision: str | None = "0008_team_invitations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "api_keys",
        sa.Column("rotated_from_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "api_keys",
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_api_keys_rotated_from",
        "api_keys",
        "api_keys",
        ["rotated_from_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column(
        "integration_configs",
        sa.Column("last_delivery_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "integration_configs",
        sa.Column("last_delivery_status", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "integration_configs",
        sa.Column("last_error_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "integration_configs",
        sa.Column("last_error_message", sa.Text(), nullable=True),
    )

    op.create_table(
        "integration_delivery_logs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=64), server_default="prometheus", nullable=False),
        sa.Column("api_key_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("key_prefix", sa.String(length=32), nullable=True),
        sa.Column("endpoint", sa.String(length=255), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=True),
        sa.Column("alert_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_incidents", sa.Integer(), server_default="0", nullable=False),
        sa.Column("deduplicated_alerts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("client_ip", postgresql.INET(), nullable=True),
        sa.Column("is_test", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["api_key_id"], ["api_keys.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "status IN ('succeeded', 'rejected', 'failed')",
            name="valid_integration_delivery_status",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_integration_delivery_logs_organization_id",
        "integration_delivery_logs",
        ["organization_id"],
    )
    op.create_index(
        "ix_integration_delivery_logs_api_key_id",
        "integration_delivery_logs",
        ["api_key_id"],
    )
    op.create_index(
        "ix_integration_delivery_logs_org_created",
        "integration_delivery_logs",
        ["organization_id", sa.text("created_at DESC")],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_integration_delivery_logs_org_created",
        table_name="integration_delivery_logs",
    )
    op.drop_index(
        "ix_integration_delivery_logs_api_key_id",
        table_name="integration_delivery_logs",
    )
    op.drop_index(
        "ix_integration_delivery_logs_organization_id",
        table_name="integration_delivery_logs",
    )
    op.drop_table("integration_delivery_logs")

    op.drop_column("integration_configs", "last_error_message")
    op.drop_column("integration_configs", "last_error_at")
    op.drop_column("integration_configs", "last_delivery_status")
    op.drop_column("integration_configs", "last_delivery_at")

    op.drop_constraint("fk_api_keys_rotated_from", "api_keys", type_="foreignkey")
    op.drop_column("api_keys", "revoked_at")
    op.drop_column("api_keys", "rotated_from_id")
