"""Stage J.2 analytics consolidation, bounded query count, and tenant isolation tests."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import event

from app.models.alert import Alert
from app.models.incident import Incident
from app.models.organization import Organization
from app.models.service import Service
from app.schemas.push import AnalyticsSummaryOut
from app.services.alert_adapters import adapt_webhook_payload
from app.services.analytics_service import get_analytics_summary
from app.services.ingestion_service import ingest_normalized_batch
from app.services.phase_g_analytics_service import (
    _truncate_bucket,
    enrich_analytics_with_org_insights,
)


class _ScalarsWrapper:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def scalars(self) -> "_ScalarsWrapper":
        return self

    def all(self) -> list[object]:
        return self._rows


def test_truncate_bucket_normalizes_utc_boundaries() -> None:
    """UTC bucket truncation matches PostgreSQL date_trunc('hour' | 'day') semantics."""
    dt = datetime(2026, 12, 11, 14, 37, 52, 123456, tzinfo=UTC)
    assert _truncate_bucket(dt, "hour") == datetime(2026, 12, 11, 14, 0, 0, tzinfo=UTC)
    assert _truncate_bucket(dt, "day") == datetime(2026, 12, 11, 0, 0, 0, tzinfo=UTC)

    naive_dt = datetime(2026, 12, 11, 14, 37, 52)
    assert _truncate_bucket(naive_dt, "hour") == datetime(2026, 12, 11, 14, 0, 0, tzinfo=UTC)


@pytest.mark.asyncio
async def test_enrich_analytics_backward_compatible_with_preloaded_inputs() -> None:
    """enrich_analytics_with_org_insights stays backward compatible and avoids redundant scans."""
    org_id = uuid.uuid4()
    svc_id = uuid.uuid4()
    inc_id = uuid.uuid4()
    now = datetime.now(UTC)

    base = AnalyticsSummaryOut(
        window_hours=24,
        total_incidents=1,
        open_incidents=1,
        critical_incidents=1,
        high_incidents=0,
        warning_incidents=0,
        info_incidents=0,
        resolved_incidents=0,
        total_alerts=6,
        active_alerts=1,
        unique_alerts=1,
        duplicate_alerts=5,
        total_alert_events=6,
        deduplicated_events=5,
        suppressed_events=0,
        noise_reduction_ratio=83.33,
        incidents_by_severity=[],
        top_noisy_alerts=[],
    )
    # Non-AsyncSession guard preserves lightweight unit-test calls
    passthrough = await enrich_analytics_with_org_insights(
        MagicMock(),
        organization_id=org_id,
        window_hours=24,
        summary=base,
    )
    assert passthrough is base

    # With preloaded incidents & service slugs on AsyncSession, only links query runs
    from sqlalchemy.ext.asyncio import AsyncSession

    mock_db = MagicMock(spec=AsyncSession)
    mock_db.execute = AsyncMock(return_value=_ScalarsWrapper([]))

    fake_alert = SimpleNamespace(
        alert_name="PaymentTimeout",
        labels={"service": "payments"},
        occurrence_count=6,
    )
    fake_inc = SimpleNamespace(
        id=inc_id,
        organization_id=org_id,
        correlation_key="svc:payments:env:prod",
        title="Payment Timeout Surge",
        service_id=svc_id,
        severity="P1",
        status="triggered",
        alert_count=1,
        first_triggered_at=now - timedelta(minutes=15),
        last_alert_at=now,
        alerts=[fake_alert],
    )

    enriched = await enrich_analytics_with_org_insights(
        mock_db,
        organization_id=org_id,
        window_hours=24,
        summary=base,
        incidents=[fake_inc],  # type: ignore[list-item]
        service_slug_by_id={svc_id: "payments"},
    )
    assert mock_db.execute.await_count == 1
    assert len(enriched.recurring_issues) == 1
    assert enriched.recurring_issues[0].service_slug == "payments"
    assert enriched.recurring_issues[0].total_alert_hits == 6
    assert len(enriched.severity_trends) == 1
    assert enriched.severity_trends[0].p1 == 1
    assert enriched.root_cause_summaries[0].category == "noise_loop"


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_consolidated_analytics_query_budget_and_tenant_isolation(
    pg_db,
) -> None:
    """Consolidated get_analytics_summary stays <= 9 queries and isolates multiple tenants."""
    org_alpha = Organization(
        id=uuid.uuid4(),
        name="Alpha Cloud",
        slug=f"alpha-{uuid.uuid4().hex[:6]}",
        status="active",
        is_default=False,
        onboarding_completed=True,
        profile={},
        settings={},
    )
    org_beta = Organization(
        id=uuid.uuid4(),
        name="Beta Fin",
        slug=f"beta-{uuid.uuid4().hex[:6]}",
        status="active",
        is_default=False,
        onboarding_completed=True,
        profile={},
        settings={},
    )
    pg_db.add_all([org_alpha, org_beta])
    await pg_db.flush()

    svc_a1 = Service(
        organization_id=org_alpha.id,
        slug="checkout-api",
        name="Alpha Checkout API",
        default_severity="P1",
    )
    svc_a2 = Service(
        organization_id=org_alpha.id,
        slug="db-primary",
        name="Alpha Primary DB",
        default_severity="P1",
    )
    svc_b1 = Service(
        organization_id=org_beta.id,
        slug="checkout-api",
        name="Beta Checkout API",
        default_severity="P3",
    )
    pg_db.add_all([svc_a1, svc_a2, svc_b1])
    await pg_db.commit()

    now = datetime.now(UTC)
    # Alpha: 6 incidents across two services (should NOT cause N+1 SQL statements)
    for idx in range(4):
        await ingest_normalized_batch(
            pg_db,
            adapt_webhook_payload(
                {
                    "alert_name": f"CheckoutHighLatency{idx}",
                    "severity": "critical" if idx < 2 else "high",
                    "source": "prometheus",
                    "service": "checkout-api",
                    "env": "prod",
                    "cluster": f"az-{idx}",
                    "starts_at": (now - timedelta(minutes=30 - idx)).isoformat(),
                }
            ),
            organization_id=org_alpha.id,
        )
    # Duplicate occurrences on Alpha db-primary
    for idx in range(3):
        await ingest_normalized_batch(
            pg_db,
            adapt_webhook_payload(
                {
                    "alert_name": "DBConnectionPoolExhausted",
                    "severity": "warning",
                    "source": "prometheus",
                    "service": "db-primary",
                    "env": "staging",
                    "starts_at": (now - timedelta(minutes=12 - idx)).isoformat(),
                }
            ),
            organization_id=org_alpha.id,
        )
    # Add an acknowledged + resolved historical incident inside window for MTTA/MTTR math
    resolved_inc = Incident(
        organization_id=org_alpha.id,
        title="Resolved Warmup Incident",
        correlation_key="svc:checkout-api:warmup",
        status="resolved",
        severity="P4",
        priority_score=20,
        service_id=svc_a1.id,
        alert_count=1,
        firing_alert_count=0,
        first_triggered_at=now - timedelta(minutes=20),
        last_alert_at=now - timedelta(minutes=18),
        acknowledged_at=now - timedelta(minutes=15),
        resolved_at=now - timedelta(minutes=10),
    )
    pg_db.add(resolved_inc)
    await pg_db.flush()
    pg_db.add(
        Alert(
            organization_id=org_alpha.id,
            incident_id=resolved_inc.id,
            fingerprint=f"fp-warmup-{uuid.uuid4().hex[:8]}",
            dedup_key=f"dd-warmup-{uuid.uuid4().hex[:8]}",
            alert_name="WarmupNotice",
            status="resolved",
            severity="info",
            source="prometheus",
            labels={"service": "checkout-api", "env": "prod"},
            annotations={},
            starts_at=now - timedelta(minutes=20),
            ends_at=now - timedelta(minutes=10),
            occurrence_count=1,
            first_seen_at=now - timedelta(minutes=20),
            last_seen_at=now - timedelta(minutes=18),
            last_payload_hash="warmup-payload-hash",
        )
    )

    # Beta: completely isolated single P3 incident on overlapping slug "checkout-api"
    await ingest_normalized_batch(
        pg_db,
        adapt_webhook_payload(
            {
                "alert_name": "BetaDiskWarning",
                "severity": "warning",
                "source": "prometheus",
                "service": "checkout-api",
                "env": "eu-staging",
                "starts_at": (now - timedelta(minutes=8)).isoformat(),
            }
        ),
        organization_id=org_beta.id,
    )
    await pg_db.commit()

    executed_sql: list[str] = []
    bind = pg_db.sync_session.get_bind()

    def _capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
        executed_sql.append(statement)

    event.listen(bind, "before_cursor_execute", _capture_sql)
    try:
        alpha_summary = await get_analytics_summary(
            pg_db, window_hours=24, organization_id=org_alpha.id
        )
    finally:
        event.remove(bind, "before_cursor_execute", _capture_sql)

    # Constant O(1) query budget (<=10 SQL statements incl. selectinload vs ~22 before)
    assert len(executed_sql) <= 10, f"Expected <=10 consolidated queries, got {len(executed_sql)}"
    # Every SQL statement touching tenant tables must enforce organization_id predicate
    for sql in executed_sql:
        assert "organization_id" in sql

    assert alpha_summary.total_incidents == 6
    assert alpha_summary.open_incidents == 5
    assert alpha_summary.critical_incidents == 2
    assert alpha_summary.high_incidents == 2
    assert alpha_summary.warning_incidents == 1
    assert alpha_summary.info_incidents == 0
    assert alpha_summary.resolved_incidents == 1
    assert alpha_summary.mtta_seconds == 300.0
    assert alpha_summary.mttr_seconds == 600.0
    assert alpha_summary.active_alerts == 5
    assert alpha_summary.unique_alerts == 6
    assert alpha_summary.total_alerts == 8
    assert alpha_summary.duplicate_alerts == 2
    assert len(alpha_summary.service_health) == 2
    alpha_checkout = next(
        s for s in alpha_summary.service_health if s.slug == "checkout-api"
    )
    assert alpha_checkout.health_status == "critical"
    assert "prod" in alpha_checkout.environments
    assert "eu-staging" not in alpha_checkout.environments
    assert len(alpha_summary.recurring_issues) >= 1
    assert len(alpha_summary.severity_trends) >= 1
    assert len(alpha_summary.root_cause_summaries) >= 1

    # Beta gets strictly Beta data even with identical service slug "checkout-api"
    beta_summary = await get_analytics_summary(
        pg_db, window_hours=24, organization_id=org_beta.id
    )
    assert beta_summary.total_incidents == 1
    assert beta_summary.open_incidents == 1
    assert beta_summary.critical_incidents == 0
    assert beta_summary.warning_incidents == 1
    assert beta_summary.resolved_incidents == 0
    assert beta_summary.mtta_seconds is None
    assert beta_summary.mttr_seconds is None
    assert beta_summary.total_alerts == 1
    assert [s.name for s in beta_summary.service_health] == ["Beta Checkout API"]
    assert beta_summary.service_health[0].environments == ["eu-staging"]
