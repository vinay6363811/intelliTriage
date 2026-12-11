"""Add onboarding_completed, company_registrations, and password_reset_tokens for Phase C.

Revision ID: 0007_company_onboarding
Revises: 0006_multi_tenancy
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007_company_onboarding"
down_revision: str | None = "0006_multi_tenancy"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column(
            "onboarding_completed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    # Mark existing Default / seeded organizations as having completed initial onboarding
    op.execute(
        sa.text("UPDATE organizations SET onboarding_completed = true WHERE is_default = true")
    )
    op.alter_column("organizations", "onboarding_completed", server_default=None)

    op.create_table(
        "company_registrations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("company_name", sa.String(length=128), nullable=False),
        sa.Column("company_slug", sa.String(length=128), nullable=False),
        sa.Column("official_email", sa.String(length=255), nullable=False),
        sa.Column("admin_name", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "profile",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("verification_token_hash", sa.String(length=128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("verification_token_hash"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "status IN ('pending', 'verified', 'superseded', 'expired')",
            name="valid_reg_status",
        ),
    )
    op.create_index(
        "ix_company_registrations_company_slug",
        "company_registrations",
        ["company_slug"],
    )
    op.create_index(
        "ix_company_registrations_official_email",
        "company_registrations",
        ["official_email"],
    )
    op.create_index(
        "ix_company_registrations_email_status",
        "company_registrations",
        ["official_email", "status"],
    )
    op.create_index(
        "ix_company_registrations_slug_status",
        "company_registrations",
        ["company_slug", "status"],
    )

    op.create_table(
        "password_reset_tokens",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_ip", postgresql.INET(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_password_reset_tokens_user_active",
        "password_reset_tokens",
        ["user_id", "used_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_password_reset_tokens_user_active", table_name="password_reset_tokens")
    op.drop_table("password_reset_tokens")

    op.drop_index("ix_company_registrations_slug_status", table_name="company_registrations")
    op.drop_index("ix_company_registrations_email_status", table_name="company_registrations")
    op.drop_index("ix_company_registrations_official_email", table_name="company_registrations")
    op.drop_index("ix_company_registrations_company_slug", table_name="company_registrations")
    op.drop_table("company_registrations")

    op.drop_column("organizations", "onboarding_completed")
