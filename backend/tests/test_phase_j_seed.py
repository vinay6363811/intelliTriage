"""Tests for optional multi-tenant demo seeding safety, isolation, and idempotency."""

import pytest
from sqlalchemy import func, select

from app import cli
from app.core.config import get_settings
from app.models.incident import Incident
from app.models.organization import Organization
from app.models.service import EscalationPolicy, EscalationStep, Service
from app.models.user import Team, TeamMember, User


@pytest.mark.asyncio
async def test_seed_demo_multi_tenant_refuses_non_dev_environments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit --multi-tenant demo seed blocks production and staging environments."""
    settings = get_settings()

    monkeypatch.setattr(settings, "APP_ENV", "production")
    with pytest.raises(RuntimeError, match="APP_ENV=production"):
        await cli.seed_demo_data(include_multi_tenant=True)

    monkeypatch.setattr(settings, "APP_ENV", "staging")
    with pytest.raises(RuntimeError, match="unsupported"):
        await cli.seed_demo_data(include_multi_tenant=True)


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_seed_demo_multi_tenant_is_isolated_and_idempotent(
    pg_session_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """seed_demo_data(include_multi_tenant=True) seeds secondary org & is idempotent."""
    settings = get_settings()
    monkeypatch.setattr(settings, "APP_ENV", "test")
    monkeypatch.setattr(cli, "get_session_factory", lambda: pg_session_factory)

    async def _noop_dispose() -> None:
        return None

    monkeypatch.setattr(cli, "dispose_engine", _noop_dispose)

    await cli.seed_demo_data(include_multi_tenant=True)

    async with pg_session_factory() as db:
        acme = (
            await db.execute(select(Organization).where(Organization.slug == "acme-fintech-demo"))
        ).scalar_one_or_none()
        assert acme is not None
        assert acme.is_default is False

        acme_team = (
            await db.execute(
                select(Team).where(Team.organization_id == acme.id, Team.slug == "finops-oncall")
            )
        ).scalar_one()
        member_cnt = int(
            (
                await db.execute(
                    select(func.count(TeamMember.user_id)).where(
                        TeamMember.organization_id == acme.id,
                        TeamMember.team_id == acme_team.id,
                    )
                )
            ).scalar_one()
        )
        assert member_cnt == 2

        policy = (
            await db.execute(
                select(EscalationPolicy).where(
                    EscalationPolicy.organization_id == acme.id,
                    EscalationPolicy.name == "Acme FinOps 2-Step Escalation",
                )
            )
        ).scalar_one()
        steps = list(
            (
                await db.execute(
                    select(EscalationStep)
                    .where(EscalationStep.policy_id == policy.id)
                    .order_by(EscalationStep.step_order.asc())
                )
            )
            .scalars()
            .all()
        )
        assert len(steps) == 2
        assert steps[0].delay_minutes == 0
        assert steps[0].target_type == "team"
        assert steps[1].delay_minutes == 15
        assert steps[1].target_type == "user"

        ledger_svc = (
            await db.execute(
                select(Service).where(
                    Service.organization_id == acme.id, Service.slug == "ledger-api"
                )
            )
        ).scalar_one()
        assert ledger_svc.escalation_policy_id == policy.id

        esc_inc = (
            await db.execute(
                select(Incident).where(Incident.organization_id == acme.id)
            )
        ).scalar_one()
        assert esc_inc.escalation_step == 1
        assert esc_inc.next_escalation_at is not None

        # Simulate operator renaming Acme Admin name & ensure second seed run does NOT overwrite
        acme_admin = (
            await db.execute(
                select(User).where(User.email == "admin.acme@demo.intellitriage.invalid")
            )
        ).scalar_one()
        acme_admin.full_name = "Custom Edited Admin Name"
        await db.commit()

    # Run second time: must remain strictly idempotent & preserve existing user data
    await cli.seed_demo_data(include_multi_tenant=True)

    async with pg_session_factory() as db:
        acme = (
            await db.execute(select(Organization).where(Organization.slug == "acme-fintech-demo"))
        ).scalar_one()
        acme_admin = (
            await db.execute(
                select(User).where(User.email == "admin.acme@demo.intellitriage.invalid")
            )
        ).scalar_one()
        assert acme_admin.full_name == "Custom Edited Admin Name"
        inc_cnt = int(
            (
                await db.execute(
                    select(func.count(Incident.id)).where(Incident.organization_id == acme.id)
                )
            ).scalar_one()
        )
        assert inc_cnt == 1
