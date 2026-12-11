"""Add multi-tenant organizations, memberships, and organization_id isolation across all tables.

Revision ID: 0006_multi_tenancy
Revises: 0005_push_preferences
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006_multi_tenancy"
down_revision: str | Sequence[str] | None = "0005_push_preferences"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LEGACY_ORG_ID = "00000000-0000-4000-8000-000000000001"

# Ordered parent-first for clean backfill, child-first for clean downgrade
_TENANT_TABLES: tuple[str, ...] = (
    "refresh_tokens",
    "teams",
    "team_members",
    "escalation_policies",
    "escalation_steps",
    "services",
    "service_dependencies",
    "correlation_rules",
    "incidents",
    "incident_timeline",
    "incident_alerts",
    "alerts",
    "alert_events",
    "silence_rules",
    "webhook_deliveries",
    "api_keys",
    "push_subscriptions",
    "notification_logs",
    "integration_configs",
    "audit_logs",
)


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("slug", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "profile",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "settings",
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
        sa.UniqueConstraint("slug", name="uq_organizations_slug"),
        sa.CheckConstraint(
            "status IN ('active', 'suspended', 'archived')",
            name="valid_org_status",
        ),
    )
    op.create_index("ix_organizations_slug", "organizations", ["slug"])

    op.create_table(
        "organization_memberships",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False, server_default="engineer"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("invited_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "joined_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["invited_by"], ["users.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("organization_id", "user_id", name="uq_org_membership_org_user"),
        sa.CheckConstraint("role IN ('org_admin', 'engineer', 'viewer')", name="valid_org_role"),
    )
    op.create_index(
        "ix_organization_memberships_organization_id",
        "organization_memberships",
        ["organization_id"],
    )
    op.create_index("ix_organization_memberships_user_id", "organization_memberships", ["user_id"])

    # Seed the deterministic legacy/default organization before backfilling existing data
    op.execute(
        sa.text(
            """
            INSERT INTO organizations (id, name, slug, status, is_default, profile, settings)
            VALUES (
                CAST(:org_id AS uuid),
                'Default Organization',
                'default-org',
                'active',
                true,
                '{}'::jsonb,
                '{}'::jsonb
            )
            ON CONFLICT (id) DO NOTHING
            """
        ).bindparams(org_id=LEGACY_ORG_ID)
    )

    op.add_column(
        "users",
        sa.Column("default_organization_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_users_default_organization_id_organizations",
        "users",
        "organizations",
        ["default_organization_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_users_default_organization_id", "users", ["default_organization_id"])
    op.execute(
        sa.text("UPDATE users SET default_organization_id = CAST(:org_id AS uuid)")
        .bindparams(org_id=LEGACY_ORG_ID)
    )
    op.execute(
        sa.text(
            """
            INSERT INTO organization_memberships (
                id, organization_id, user_id, role, is_active, joined_at, created_at, updated_at
            )
            SELECT
                gen_random_uuid(),
                CAST(:org_id AS uuid),
                u.id,
                CASE u.role
                    WHEN 'admin' THEN 'org_admin'
                    WHEN 'responder' THEN 'engineer'
                    ELSE 'viewer'
                END,
                u.is_active,
                u.created_at,
                NOW(),
                NOW()
            FROM users u
            ON CONFLICT (organization_id, user_id) DO NOTHING
            """
        ).bindparams(org_id=LEGACY_ORG_ID)
    )

    for tbl in _TENANT_TABLES:
        op.add_column(
            tbl,
            sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=True),
        )

    # Preserve relational consistency during backfill, falling back to legacy org where unlinked
    root_tables = (
        "refresh_tokens",
        "teams",
        "escalation_policies",
        "services",
        "correlation_rules",
        "incidents",
        "silence_rules",
        "webhook_deliveries",
        "api_keys",
        "push_subscriptions",
        "integration_configs",
        "audit_logs",
    )
    for tbl in root_tables:
        op.execute(
            sa.text(
                f"UPDATE {tbl} SET organization_id = CAST(:org_id AS uuid) "
                "WHERE organization_id IS NULL"
            ).bindparams(org_id=LEGACY_ORG_ID)
        )

    op.execute(
        sa.text(
            """
            UPDATE team_members tm
            SET organization_id = COALESCE(
                (SELECT t.organization_id FROM teams t WHERE t.id = tm.team_id),
                CAST(:org_id AS uuid)
            )
            WHERE tm.organization_id IS NULL
            """
        ).bindparams(org_id=LEGACY_ORG_ID)
    )
    op.execute(
        sa.text(
            """
            UPDATE escalation_steps es
            SET organization_id = COALESCE(
                (SELECT ep.organization_id FROM escalation_policies ep WHERE ep.id = es.policy_id),
                CAST(:org_id AS uuid)
            )
            WHERE es.organization_id IS NULL
            """
        ).bindparams(org_id=LEGACY_ORG_ID)
    )
    op.execute(
        sa.text(
            """
            UPDATE service_dependencies sd
            SET organization_id = COALESCE(
                (SELECT s.organization_id FROM services s WHERE s.id = sd.service_id),
                CAST(:org_id AS uuid)
            )
            WHERE sd.organization_id IS NULL
            """
        ).bindparams(org_id=LEGACY_ORG_ID)
    )
    op.execute(
        sa.text(
            """
            UPDATE incident_timeline it
            SET organization_id = COALESCE(
                (SELECT i.organization_id FROM incidents i WHERE i.id = it.incident_id),
                CAST(:org_id AS uuid)
            )
            WHERE it.organization_id IS NULL
            """
        ).bindparams(org_id=LEGACY_ORG_ID)
    )
    op.execute(
        sa.text(
            """
            UPDATE incident_alerts ia
            SET organization_id = COALESCE(
                (SELECT i.organization_id FROM incidents i WHERE i.id = ia.incident_id),
                CAST(:org_id AS uuid)
            )
            WHERE ia.organization_id IS NULL
            """
        ).bindparams(org_id=LEGACY_ORG_ID)
    )
    op.execute(
        sa.text(
            """
            UPDATE alerts a
            SET organization_id = COALESCE(
                (SELECT i.organization_id FROM incidents i WHERE i.id = a.incident_id),
                CAST(:org_id AS uuid)
            )
            WHERE a.organization_id IS NULL
            """
        ).bindparams(org_id=LEGACY_ORG_ID)
    )
    op.execute(
        sa.text(
            """
            UPDATE alert_events ae
            SET organization_id = COALESCE(
                (SELECT a.organization_id FROM alerts a WHERE a.id = ae.alert_id),
                (SELECT i.organization_id FROM incidents i WHERE i.id = ae.incident_id),
                CAST(:org_id AS uuid)
            )
            WHERE ae.organization_id IS NULL
            """
        ).bindparams(org_id=LEGACY_ORG_ID)
    )
    op.execute(
        sa.text(
            """
            UPDATE notification_logs nl
            SET organization_id = COALESCE(
                (SELECT i.organization_id FROM incidents i WHERE i.id = nl.incident_id),
                CAST(:org_id AS uuid)
            )
            WHERE nl.organization_id IS NULL
            """
        ).bindparams(org_id=LEGACY_ORG_ID)
    )

    for tbl in _TENANT_TABLES:
        op.alter_column(tbl, "organization_id", nullable=False)
        op.create_foreign_key(
            f"fk_{tbl}_organization_id_organizations",
            tbl,
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.create_index(f"ix_{tbl}_organization_id", tbl, ["organization_id"])

    # Convert global unique constraints & indexes to organization-scoped composites
    op.drop_constraint("uq_teams_name", "teams", type_="unique")
    op.drop_constraint("uq_teams_slug", "teams", type_="unique")
    op.create_unique_constraint("uq_teams_org_name", "teams", ["organization_id", "name"])
    op.create_unique_constraint("uq_teams_org_slug", "teams", ["organization_id", "slug"])

    op.drop_constraint("uq_escalation_policies_name", "escalation_policies", type_="unique")
    op.create_unique_constraint(
        "uq_escalation_policies_org_name",
        "escalation_policies",
        ["organization_id", "name"],
    )

    op.drop_constraint("uq_services_slug", "services", type_="unique")
    op.create_unique_constraint("uq_services_org_slug", "services", ["organization_id", "slug"])

    op.create_index(
        "ix_service_dependencies_org_svc",
        "service_dependencies",
        ["organization_id", "service_id"],
    )

    op.drop_constraint("uq_correlation_rules_name", "correlation_rules", type_="unique")
    op.create_unique_constraint(
        "uq_correlation_rules_org_name",
        "correlation_rules",
        ["organization_id", "name"],
    )

    op.create_index(
        "ix_incidents_org_corr_lookup",
        "incidents",
        ["organization_id", "correlation_key", "status", sa.text("last_alert_at DESC")],
    )
    op.create_index(
        "ix_incidents_org_queue_feed",
        "incidents",
        ["organization_id", "status", "severity", sa.text("last_alert_at DESC")],
    )

    op.drop_index("uq_alerts_active_dedup_key", table_name="alerts")
    op.create_index(
        "uq_alerts_active_dedup_key",
        "alerts",
        ["organization_id", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("status = 'firing'"),
    )
    op.create_index(
        "ix_alerts_org_last_seen",
        "alerts",
        ["organization_id", sa.text("last_seen_at DESC")],
    )
    op.create_index(
        "ix_alert_events_org_received",
        "alert_events",
        ["organization_id", sa.text("received_at DESC")],
    )
    op.create_index("ix_silence_rules_org_ends", "silence_rules", ["organization_id", "ends_at"])

    op.drop_constraint(
        "uq_webhook_deliveries_idempotency_key",
        "webhook_deliveries",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_webhook_deliveries_org_idem",
        "webhook_deliveries",
        ["organization_id", "idempotency_key"],
    )

    op.drop_constraint("uq_push_subscriptions_endpoint", "push_subscriptions", type_="unique")
    op.create_unique_constraint(
        "uq_push_subscriptions_org_endpoint",
        "push_subscriptions",
        ["organization_id", "endpoint"],
    )
    op.create_index(
        "ix_notification_logs_org_dedup",
        "notification_logs",
        ["organization_id", "dedup_tag"],
    )

    op.drop_constraint("uq_integration_configs_provider", "integration_configs", type_="unique")
    op.create_unique_constraint(
        "uq_integration_configs_org_provider",
        "integration_configs",
        ["organization_id", "provider"],
    )
    op.create_index(
        "ix_audit_logs_org_created",
        "audit_logs",
        ["organization_id", sa.text("created_at DESC")],
    )


def downgrade() -> None:
    op.drop_index("ix_audit_logs_org_created", table_name="audit_logs")
    op.drop_constraint(
        "uq_integration_configs_org_provider", "integration_configs", type_="unique"
    )
    op.create_unique_constraint(
        "uq_integration_configs_provider", "integration_configs", ["provider"]
    )

    op.drop_index("ix_notification_logs_org_dedup", table_name="notification_logs")
    op.drop_constraint(
        "uq_push_subscriptions_org_endpoint", "push_subscriptions", type_="unique"
    )
    op.create_unique_constraint(
        "uq_push_subscriptions_endpoint", "push_subscriptions", ["endpoint"]
    )

    op.drop_constraint("uq_webhook_deliveries_org_idem", "webhook_deliveries", type_="unique")
    op.create_unique_constraint(
        "uq_webhook_deliveries_idempotency_key",
        "webhook_deliveries",
        ["idempotency_key"],
    )

    op.drop_index("ix_silence_rules_org_ends", table_name="silence_rules")
    op.drop_index("ix_alert_events_org_received", table_name="alert_events")
    op.drop_index("ix_alerts_org_last_seen", table_name="alerts")
    op.drop_index("uq_alerts_active_dedup_key", table_name="alerts")
    op.create_index(
        "uq_alerts_active_dedup_key",
        "alerts",
        ["dedup_key"],
        unique=True,
        postgresql_where=sa.text("status = 'firing'"),
    )

    op.drop_index("ix_incidents_org_queue_feed", table_name="incidents")
    op.drop_index("ix_incidents_org_corr_lookup", table_name="incidents")

    op.drop_constraint("uq_correlation_rules_org_name", "correlation_rules", type_="unique")
    op.create_unique_constraint("uq_correlation_rules_name", "correlation_rules", ["name"])

    op.drop_index("ix_service_dependencies_org_svc", table_name="service_dependencies")

    op.drop_constraint("uq_services_org_slug", "services", type_="unique")
    op.create_unique_constraint("uq_services_slug", "services", ["slug"])

    op.drop_constraint("uq_escalation_policies_org_name", "escalation_policies", type_="unique")
    op.create_unique_constraint("uq_escalation_policies_name", "escalation_policies", ["name"])

    op.drop_constraint("uq_teams_org_slug", "teams", type_="unique")
    op.drop_constraint("uq_teams_org_name", "teams", type_="unique")
    op.create_unique_constraint("uq_teams_name", "teams", ["name"])
    op.create_unique_constraint("uq_teams_slug", "teams", ["slug"])

    for tbl in reversed(_TENANT_TABLES):
        op.drop_index(f"ix_{tbl}_organization_id", table_name=tbl)
        op.drop_constraint(f"fk_{tbl}_organization_id_organizations", tbl, type_="foreignkey")
        op.drop_column(tbl, "organization_id")

    op.drop_index("ix_users_default_organization_id", table_name="users")
    op.drop_constraint(
        "fk_users_default_organization_id_organizations", "users", type_="foreignkey"
    )
    op.drop_column("users", "default_organization_id")

    op.drop_index("ix_organization_memberships_user_id", table_name="organization_memberships")
    op.drop_index(
        "ix_organization_memberships_organization_id",
        table_name="organization_memberships",
    )
    op.drop_table("organization_memberships")
    op.drop_index("ix_organizations_slug", table_name="organizations")
    op.drop_table("organizations")
