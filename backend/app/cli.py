"""CLI helper for seeding initial data and generating VAPID keys."""

import argparse
import asyncio
import base64
import secrets
from datetime import UTC, datetime, timedelta

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import generate_api_key, hash_password, normalize_org_role
from app.db.session import dispose_engine, get_session_factory
from app.models.alert import Alert, AlertEvent
from app.models.incident import CorrelationRule, Incident, IncidentAlert, IncidentTimeline
from app.models.notification import ApiKey
from app.models.organization import (
    LEGACY_ORG_ID,
    LEGACY_ORG_NAME,
    LEGACY_ORG_SLUG,
    Organization,
    OrganizationMembership,
)
from app.models.service import EscalationPolicy, EscalationStep, Service, ServiceDependency
from app.models.user import Team, TeamMember, User
from app.services.deduplication_service import (
    compute_canonical_fingerprint,
    compute_dedup_key,
    compute_payload_hash,
)


async def seed_database() -> None:
    """Idempotently seed default org, admin user, Core SRE team, services, rules & API key."""
    settings = get_settings()
    factory = get_session_factory()
    async with factory() as db:
        org = (
            await db.execute(select(Organization).where(Organization.id == LEGACY_ORG_ID))
        ).scalar_one_or_none()
        if org is None:
            org = Organization(
                id=LEGACY_ORG_ID,
                name=LEGACY_ORG_NAME,
                slug=LEGACY_ORG_SLUG,
                status="active",
                is_default=True,
                onboarding_completed=True,
                profile={"seeded": True},
                settings={},
            )
            db.add(org)
            await db.flush()

        email = settings.BOOTSTRAP_ADMIN_EMAIL.strip().lower()
        user_res = await db.execute(select(User).where(User.email == email))
        admin = user_res.scalar_one_or_none()
        if admin is None:
            admin = User(
                email=email,
                full_name=settings.BOOTSTRAP_ADMIN_NAME,
                password_hash=hash_password(settings.BOOTSTRAP_ADMIN_PASSWORD),
                role="admin",
                default_organization_id=org.id,
                is_active=True,
            )
            db.add(admin)
            await db.flush()
            print(f"Created admin user: {email}")
        else:
            if admin.default_organization_id is None:
                admin.default_organization_id = org.id
            print(f"Admin user already exists: {email}")

        admin_mem = (
            await db.execute(
                select(OrganizationMembership)
                .where(OrganizationMembership.organization_id == org.id)
                .where(OrganizationMembership.user_id == admin.id)
            )
        ).scalar_one_or_none()
        if admin_mem is None:
            db.add(
                OrganizationMembership(
                    organization_id=org.id,
                    user_id=admin.id,
                    role="org_admin",
                    is_active=True,
                )
            )

        team_res = await db.execute(
            select(Team).where(Team.organization_id == org.id, Team.slug == "core-sre")
        )
        team = team_res.scalar_one_or_none()
        if team is None:
            team = Team(
                organization_id=org.id,
                name="Core SRE",
                slug="core-sre",
                description="Primary on-call reliability engineering team",
            )
            db.add(team)
            await db.flush()
            db.add(
                TeamMember(
                    organization_id=org.id,
                    team_id=team.id,
                    user_id=admin.id,
                    team_role="lead",
                )
            )

        sample_services = [
            ("checkout-api", "Checkout API", "P1"),
            ("payments-worker", "Payments Worker", "P1"),
            ("postgres-primary", "PostgreSQL Primary", "P1"),
            ("intellitriage-api", "IntelliTriage Platform", "P2"),
        ]
        checkout_svc_id = None
        postgres_svc_id = None
        for slug, name, sev in sample_services:
            res = await db.execute(
                select(Service).where(Service.organization_id == org.id, Service.slug == slug)
            )
            svc = res.scalar_one_or_none()
            if svc is None:
                svc = Service(
                    organization_id=org.id,
                    slug=slug,
                    name=name,
                    owner_team_id=team.id,
                    default_severity=sev,
                )
                db.add(svc)
                await db.flush()
            if slug == "checkout-api":
                checkout_svc_id = svc.id
            elif slug == "postgres-primary":
                postgres_svc_id = svc.id

        if checkout_svc_id and postgres_svc_id:
            dep_exists = (
                await db.execute(
                    select(ServiceDependency)
                    .where(ServiceDependency.organization_id == org.id)
                    .where(ServiceDependency.service_id == checkout_svc_id)
                    .where(ServiceDependency.depends_on_service_id == postgres_svc_id)
                )
            ).scalar_one_or_none()
            if dep_exists is None:
                db.add(
                    ServiceDependency(
                        organization_id=org.id,
                        service_id=checkout_svc_id,
                        depends_on_service_id=postgres_svc_id,
                        dependency_type="hard",
                    )
                )

        rule_res = await db.execute(
            select(CorrelationRule).where(
                CorrelationRule.organization_id == org.id,
                CorrelationRule.name == "Group Prod Service Outages",
            )
        )
        if rule_res.scalar_one_or_none() is None:
            db.add(
                CorrelationRule(
                    organization_id=org.id,
                    name="Group Prod Service Outages",
                    description=(
                        "Correlates production alerts sharing cluster and service within 30m"
                    ),
                    priority=10,
                    is_enabled=True,
                    match_labels={"env": "prod"},
                    group_by_keys=["env", "cluster", "service"],
                    time_window_seconds=1800,
                    target_service_id=checkout_svc_id,
                )
            )

        key_res = await db.execute(
            select(ApiKey).where(
                ApiKey.organization_id == org.id,
                ApiKey.name == "Prometheus Alertmanager Dev",
            )
        )
        if key_res.scalar_one_or_none() is None:
            plaintext, prefix, digest = generate_api_key()
            db.add(
                ApiKey(
                    organization_id=org.id,
                    name="Prometheus Alertmanager Dev",
                    key_prefix=prefix,
                    key_hash=digest,
                    scopes=["ingest:alerts"],
                    created_by=admin.id,
                    is_active=True,
                )
            )
            print(f"Generated Alertmanager API Key (save this once): {plaintext}")

        await db.commit()
    await dispose_engine()


async def _seed_multi_tenant_escalation_dataset(db, now: datetime) -> None:
    """Idempotently populate a secondary isolated demo org, team, policy & escalation incident.

    Strictly restricted to explicit opt-in during development/test; never overwrites
    or deletes existing records and generates fresh random passwords on creation.
    """
    org_slug = "acme-fintech-demo"
    org = (
        await db.execute(select(Organization).where(Organization.slug == org_slug))
    ).scalar_one_or_none()
    if org is None:
        org = Organization(
            name="Acme FinTech Demo",
            slug=org_slug,
            status="active",
            is_default=False,
            onboarding_completed=True,
            profile={"industry": "FinTech", "timezone": "UTC", "seeded": True},
            settings={"correlation_window_seconds": 1800},
        )
        db.add(org)
        await db.flush()
        print(f"Created demo organization: {org.slug}")

    tenant_users_spec = [
        ("admin.acme@demo.intellitriage.invalid", "Jordan Vance (Acme Admin)", "admin", "lead"),
        (
            "oncall.acme@demo.intellitriage.invalid",
            "Priya Nair (Acme On-Call)",
            "responder",
            "member",
        ),
    ]
    tenant_users: dict[str, User] = {}
    for email, full_name, role, _team_role in tenant_users_spec:
        u = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if u is None:
            ephemeral_pw = f"Demo-{secrets.token_urlsafe(12)}-Aa1!"
            u = User(
                email=email,
                full_name=full_name,
                password_hash=hash_password(ephemeral_pw),
                role=role,
                default_organization_id=org.id,
                is_active=True,
            )
            db.add(u)
            await db.flush()
            print(f"Created secondary-org demo user ({role}): {email}")
        tenant_users[email] = u

        membership = (
            await db.execute(
                select(OrganizationMembership).where(
                    OrganizationMembership.organization_id == org.id,
                    OrganizationMembership.user_id == u.id,
                )
            )
        ).scalar_one_or_none()
        if membership is None:
            db.add(
                OrganizationMembership(
                    organization_id=org.id,
                    user_id=u.id,
                    role=normalize_org_role(role, strict=True),
                    is_active=True,
                )
            )

    team = (
        await db.execute(
            select(Team).where(Team.organization_id == org.id, Team.slug == "finops-oncall")
        )
    ).scalar_one_or_none()
    if team is None:
        team = Team(
            organization_id=org.id,
            name="FinOps On-Call",
            slug="finops-oncall",
            description="Secondary organization ledger & settlement response team",
        )
        db.add(team)
        await db.flush()

    for email, _full_name, _role, t_role in tenant_users_spec:
        usr = tenant_users[email]
        tm = (
            await db.execute(
                select(TeamMember).where(
                    TeamMember.organization_id == org.id,
                    TeamMember.team_id == team.id,
                    TeamMember.user_id == usr.id,
                )
            )
        ).scalar_one_or_none()
        if tm is None:
            db.add(
                TeamMember(
                    organization_id=org.id,
                    team_id=team.id,
                    user_id=usr.id,
                    team_role=t_role,
                )
            )

    policy_name = "Acme FinOps 2-Step Escalation"
    policy = (
        await db.execute(
            select(EscalationPolicy).where(
                EscalationPolicy.organization_id == org.id,
                EscalationPolicy.name == policy_name,
            )
        )
    ).scalar_one_or_none()
    if policy is None:
        policy = EscalationPolicy(
            organization_id=org.id,
            name=policy_name,
            description="Immediate FinOps team page followed by admin escalation at +15m",
        )
        db.add(policy)
        await db.flush()
        db.add_all(
            [
                EscalationStep(
                    organization_id=org.id,
                    policy_id=policy.id,
                    step_order=1,
                    delay_minutes=0,
                    target_type="team",
                    target_id=team.id,
                ),
                EscalationStep(
                    organization_id=org.id,
                    policy_id=policy.id,
                    step_order=2,
                    delay_minutes=15,
                    target_type="user",
                    target_id=tenant_users["admin.acme@demo.intellitriage.invalid"].id,
                ),
            ]
        )

    ledger_svc = (
        await db.execute(
            select(Service).where(Service.organization_id == org.id, Service.slug == "ledger-api")
        )
    ).scalar_one_or_none()
    if ledger_svc is None:
        ledger_svc = Service(
            organization_id=org.id,
            slug="ledger-api",
            name="Acme Ledger API",
            owner_team_id=team.id,
            escalation_policy_id=policy.id,
            default_severity="P1",
        )
        db.add(ledger_svc)
        await db.flush()

    settlement_svc = (
        await db.execute(
            select(Service).where(
                Service.organization_id == org.id, Service.slug == "settlement-db"
            )
        )
    ).scalar_one_or_none()
    if settlement_svc is None:
        settlement_svc = Service(
            organization_id=org.id,
            slug="settlement-db",
            name="Acme Settlement DB",
            owner_team_id=team.id,
            escalation_policy_id=policy.id,
            default_severity="P1",
        )
        db.add(settlement_svc)
        await db.flush()

    existing_dep = (
        await db.execute(
            select(ServiceDependency).where(
                ServiceDependency.organization_id == org.id,
                ServiceDependency.service_id == ledger_svc.id,
                ServiceDependency.depends_on_service_id == settlement_svc.id,
            )
        )
    ).scalar_one_or_none()
    if existing_dep is None:
        db.add(
            ServiceDependency(
                organization_id=org.id,
                service_id=ledger_svc.id,
                depends_on_service_id=settlement_svc.id,
                dependency_type="hard",
            )
        )

    esc_corr_key = "demo:acme:prod:us-east-1:svc=ledger-api:escalation"
    existing_inc = (
        await db.execute(
            select(Incident).where(
                Incident.organization_id == org.id,
                Incident.correlation_key == esc_corr_key,
            )
        )
    ).scalar_one_or_none()
    if existing_inc is None:
        esc_inc = Incident(
            organization_id=org.id,
            title="Acme Ledger Settlement Latency Spike",
            summary=(
                "Synthetic multi-tenant demo incident at escalation step 1 awaiting +15m step 2."
            ),
            correlation_key=esc_corr_key,
            status="triggered",
            severity="P1",
            priority_score=98,
            service_id=ledger_svc.id,
            alert_count=1,
            firing_alert_count=1,
            first_triggered_at=now - timedelta(minutes=3),
            last_alert_at=now - timedelta(minutes=1),
            escalation_step=1,
            next_escalation_at=now + timedelta(minutes=12),
            metadata_json={"demo": True, "multi_tenant_seed": True},
        )
        db.add(esc_inc)
        await db.flush()

        labels = {
            "alertname": "LedgerSettlementLatencyHigh",
            "severity": "critical",
            "service": "ledger-api",
            "env": "prod",
            "cluster": "us-east-1",
            "instance": "ledger-01:8080",
        }
        annotations = {"summary": "Settlement API p99 latency > 3.2s"}
        fp = compute_canonical_fingerprint(labels=labels, ignored_labels=["replica"])
        computed_dkey = compute_dedup_key(
            source="prometheus",
            labels=labels,
            ignored_labels=["replica"],
            provided_fingerprint=fp,
        )
        dkey = f"demo-mt:{computed_dkey}"
        alert = Alert(
            organization_id=org.id,
            incident_id=esc_inc.id,
            fingerprint=fp,
            dedup_key=dkey,
            alert_name="LedgerSettlementLatencyHigh",
            status="firing",
            severity="critical",
            source="prometheus",
            labels=labels,
            annotations=annotations,
            starts_at=now - timedelta(minutes=3),
            occurrence_count=2,
            is_flapping=False,
            first_seen_at=now - timedelta(minutes=3),
            last_seen_at=now - timedelta(minutes=1),
            last_payload_hash=compute_payload_hash(
                status="firing", labels=labels, annotations=annotations
            ),
            raw_payload={"labels": labels, "annotations": annotations, "status": "firing"},
        )
        db.add(alert)
        await db.flush()
        db.add(
            IncidentAlert(
                organization_id=org.id,
                incident_id=esc_inc.id,
                alert_id=alert.id,
                correlation_reason="primary_trigger",
                correlation_score=100,
            )
        )
        db.add(
            IncidentTimeline(
                organization_id=org.id,
                incident_id=esc_inc.id,
                actor_type="system",
                action="policy_escalated",
                details={"step_order": 1, "policy_name": policy_name, "target_type": "team"},
                comment="Escalation Step 1 dispatched to FinOps On-Call team (demo dataset).",
                created_at=now - timedelta(minutes=3),
            )
        )


async def seed_demo_data(*, include_multi_tenant: bool = False) -> None:
    """Idempotently populate synthetic demo users, dependency graph, incidents, and alerts.

    Pass ``include_multi_tenant=True`` (CLI ``--multi-tenant``) in dev/test to also seed
    an isolated secondary organization with team rosters and a multi-step escalation example.
    """
    settings = get_settings()
    if settings.is_production:
        raise RuntimeError("Refusing to seed synthetic demo credentials when APP_ENV=production")
    if settings.APP_ENV.lower() not in {"development", "local", "test"}:
        raise RuntimeError(
            "Refusing to seed synthetic demo data outside development/local/test "
            f"(unsupported APP_ENV={settings.APP_ENV!r})"
        )
    await seed_database()
    factory = get_session_factory()
    now = datetime.now(UTC)

    async with factory() as db:
        team = (
            await db.execute(
                select(Team).where(Team.organization_id == LEGACY_ORG_ID, Team.slug == "core-sre")
            )
        ).scalar_one()

        demo_users = [
            (
                "sre.demo@intellitriage.local",
                "Maya Patel (SRE Demo)",
                "responder",
                "DemoSre123!Strong",
            ),
            (
                "oncall.demo@intellitriage.local",
                "Devon Brooks (On-Call Demo)",
                "responder",
                "DemoOncall123!Strong",
            ),
            (
                "viewer.demo@intellitriage.local",
                "Samira Khan (Viewer Demo)",
                "viewer",
                "DemoViewer123!Strong",
            ),
        ]
        user_by_email: dict[str, User] = {}
        for email, full_name, role, pw in demo_users:
            u = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
            if u is None:
                u = User(
                    email=email,
                    full_name=full_name,
                    password_hash=hash_password(pw),
                    role=role,
                    default_organization_id=LEGACY_ORG_ID,
                    is_active=True,
                )
                db.add(u)
                await db.flush()
                db.add(
                    OrganizationMembership(
                        organization_id=LEGACY_ORG_ID,
                        user_id=u.id,
                        role=normalize_org_role(role, strict=True),
                        is_active=True,
                    )
                )
                db.add(
                    TeamMember(
                        organization_id=LEGACY_ORG_ID,
                        team_id=team.id,
                        user_id=u.id,
                        team_role="member",
                    )
                )
                print(f"Created demo user ({role}): {email}")
            user_by_email[email] = u

        service_specs = [
            ("api-gateway", "Edge API Gateway", "P1"),
            ("checkout-api", "Checkout API", "P1"),
            ("payment-gateway", "Payment Gateway", "P1"),
            ("postgres-primary", "PostgreSQL Primary", "P1"),
            ("payments-worker", "Payments Worker", "P2"),
            ("redis-queue", "Redis Job Queue", "P2"),
            ("intellitriage-api", "IntelliTriage Platform", "P2"),
        ]
        svc_map: dict[str, Service] = {}
        for slug, name, sev in service_specs:
            svc = (
                await db.execute(
                    select(Service).where(
                        Service.organization_id == LEGACY_ORG_ID,
                        Service.slug == slug,
                    )
                )
            ).scalar_one_or_none()
            if svc is None:
                svc = Service(
                    organization_id=LEGACY_ORG_ID,
                    slug=slug,
                    name=name,
                    owner_team_id=team.id,
                    default_severity=sev,
                )
                db.add(svc)
                await db.flush()
            svc_map[slug] = svc

        dep_edges = [
            ("api-gateway", "checkout-api", "hard"),
            ("checkout-api", "payment-gateway", "hard"),
            ("checkout-api", "postgres-primary", "hard"),
            ("payments-worker", "redis-queue", "soft"),
            ("intellitriage-api", "postgres-primary", "hard"),
        ]
        for child_slug, parent_slug, dtype in dep_edges:
            child_id = svc_map[child_slug].id
            parent_id = svc_map[parent_slug].id
            existing_dep = (
                await db.execute(
                    select(ServiceDependency)
                    .where(ServiceDependency.organization_id == LEGACY_ORG_ID)
                    .where(ServiceDependency.service_id == child_id)
                    .where(ServiceDependency.depends_on_service_id == parent_id)
                )
            ).scalar_one_or_none()
            if existing_dep is None:
                db.add(
                    ServiceDependency(
                        organization_id=LEGACY_ORG_ID,
                        service_id=child_id,
                        depends_on_service_id=parent_id,
                        dependency_type=dtype,
                    )
                )

        sre_user = user_by_email["sre.demo@intellitriage.local"]
        oncall_user = user_by_email["oncall.demo@intellitriage.local"]

        demo_incidents: list[dict] = [
            {
                "correlation_key": "demo:prod:us-east-1:svc=checkout-api:db-sat",
                "title": "Checkout 5xx Spike & PostgreSQL Connection Saturation",
                "summary": (
                    "Correlated Postgres pool exhaustion (98%) driving checkout-api 503 responses "
                    "and p99 latency > 2.4s."
                ),
                "service_slug": "checkout-api",
                "status": "investigating",
                "severity": "P1",
                "priority_score": 100,
                "assigned_to": sre_user.id,
                "acknowledged_by": sre_user.id,
                "acknowledged_at": now - timedelta(minutes=14),
                "first_triggered_at": now - timedelta(minutes=18),
                "last_alert_at": now - timedelta(minutes=2),
                "alerts": [
                    (
                        "PostgresConnectionSaturation",
                        "critical",
                        "firing",
                        "postgres-primary",
                        6,
                        "pg-primary-01:5432",
                        "Active connections hit 196/200 max_connections in prod-us-east-1.",
                    ),
                    (
                        "Checkout5xxErrorSpike",
                        "critical",
                        "firing",
                        "checkout-api",
                        12,
                        "checkout-api-7f9b:8080",
                        "HTTP 503 error rate exceeded 18% across /api/checkout.",
                    ),
                    (
                        "CheckoutLatencyP99High",
                        "high",
                        "firing",
                        "checkout-api",
                        5,
                        "checkout-api-7f9b:8080",
                        "p99 request duration reached 2,420ms (SLO 450ms).",
                    ),
                ],
                "note": "Scaled PgBouncer pool limit check; verifying slow checkout query plan.",
            },
            {
                "correlation_key": "demo:prod:us-east-1:svc=payment-gateway:timeout",
                "title": "Payment Gateway Upstream Timeout Outage",
                "summary": (
                    "Upstream processor TLS handshake timeouts causing stalled authorizations."
                ),
                "service_slug": "payment-gateway",
                "status": "triggered",
                "severity": "P1",
                "priority_score": 95,
                "assigned_to": None,
                "acknowledged_by": None,
                "acknowledged_at": None,
                "first_triggered_at": now - timedelta(minutes=6),
                "last_alert_at": now - timedelta(minutes=1),
                "alerts": [
                    (
                        "PaymentGatewayTimeout",
                        "critical",
                        "firing",
                        "payment-gateway",
                        4,
                        "pay-gw-02:8443",
                        "Authorization upstream call timeout (> 5000ms).",
                    ),
                ],
                "note": None,
            },
            {
                "correlation_key": "demo:prod:us-east-1:svc=payments-worker:lag",
                "title": "Payments Worker Settlement Queue Backlog",
                "summary": "Async settlement consumer lag exceeding 25,000 queued jobs.",
                "service_slug": "payments-worker",
                "status": "acknowledged",
                "severity": "P2",
                "priority_score": 75,
                "assigned_to": oncall_user.id,
                "acknowledged_by": oncall_user.id,
                "acknowledged_at": now - timedelta(minutes=22),
                "first_triggered_at": now - timedelta(minutes=28),
                "last_alert_at": now - timedelta(minutes=5),
                "alerts": [
                    (
                        "PaymentsWorkerQueueLag",
                        "high",
                        "firing",
                        "payments-worker",
                        3,
                        "worker-settlement-03:9100",
                        "Consumer lag reached 28,400 messages in settlement queue.",
                    ),
                ],
                "note": "Acknowledged; scaling worker replica count from 4 to 8 pods.",
            },
            {
                "correlation_key": "demo:prod:us-east-1:svc=redis-queue:eviction",
                "title": "Redis Session & Job Cache Eviction Burst",
                "summary": "Transient cache memory pressure cleared after TTL sweep.",
                "service_slug": "redis-queue",
                "status": "resolved",
                "severity": "P3",
                "priority_score": 45,
                "assigned_to": sre_user.id,
                "acknowledged_by": sre_user.id,
                "acknowledged_at": now - timedelta(hours=3, minutes=40),
                "resolved_by": sre_user.id,
                "resolved_at": now - timedelta(hours=3, minutes=12),
                "first_triggered_at": now - timedelta(hours=4),
                "last_alert_at": now - timedelta(hours=3, minutes=15),
                "alerts": [
                    (
                        "RedisCacheEvictionsHigh",
                        "warning",
                        "resolved",
                        "redis-queue",
                        2,
                        "redis-01:6379",
                        "Eviction rate peaked at 420 keys/sec before normalizing.",
                    ),
                ],
                "note": (
                    "Verified memory headroom restored to 38% free after stale key TTL cleanup."
                ),
            },
        ]

        for item in demo_incidents:
            existing_inc = (
                await db.execute(
                    select(Incident).where(
                        Incident.organization_id == LEGACY_ORG_ID,
                        Incident.correlation_key == item["correlation_key"],
                    )
                )
            ).scalar_one_or_none()
            if existing_inc is not None:
                continue

            firing_cnt = sum(1 for a in item["alerts"] if a[2] == "firing")
            total_occ = sum(int(a[4]) for a in item["alerts"])
            inc = Incident(
                organization_id=LEGACY_ORG_ID,
                title=item["title"],
                summary=item["summary"],
                correlation_key=item["correlation_key"],
                status=item["status"],
                severity=item["severity"],
                priority_score=item["priority_score"],
                service_id=svc_map[item["service_slug"]].id,
                assigned_to=item.get("assigned_to"),
                acknowledged_by=item.get("acknowledged_by"),
                acknowledged_at=item.get("acknowledged_at"),
                resolved_by=item.get("resolved_by"),
                resolved_at=item.get("resolved_at"),
                alert_count=len(item["alerts"]),
                firing_alert_count=firing_cnt,
                first_triggered_at=item["first_triggered_at"],
                last_alert_at=item["last_alert_at"],
                metadata_json={"demo": True, "total_occurrences": total_occ},
            )
            db.add(inc)
            await db.flush()

            for aname, asev, astat, asvc, occ, instance, summary in item["alerts"]:
                labels = {
                    "alertname": aname,
                    "severity": asev,
                    "service": asvc,
                    "env": "prod",
                    "cluster": "us-east-1",
                    "instance": instance,
                }
                annotations = {
                    "summary": summary,
                    "runbook_url": f"https://runbooks.example.com/{asvc}/{aname.lower()}",
                }
                ignored = ["prometheus_replica", "replica", "receive"]
                fp = compute_canonical_fingerprint(labels=labels, ignored_labels=ignored)
                computed_dkey = compute_dedup_key(
                    source="prometheus",
                    labels=labels,
                    ignored_labels=ignored,
                    provided_fingerprint=fp,
                )
                dkey = f"demo:{computed_dkey}"
                raw_payload = {"labels": labels, "annotations": annotations, "status": astat}
                alert = Alert(
                    organization_id=LEGACY_ORG_ID,
                    incident_id=inc.id,
                    fingerprint=fp,
                    dedup_key=dkey,
                    alert_name=aname,
                    status=astat,
                    severity=asev,
                    source="prometheus",
                    labels=labels,
                    annotations=annotations,
                    starts_at=item["first_triggered_at"],
                    ends_at=item.get("resolved_at"),
                    occurrence_count=occ,
                    is_flapping=False,
                    first_seen_at=item["first_triggered_at"],
                    last_seen_at=item["last_alert_at"],
                    last_payload_hash=compute_payload_hash(
                        status=astat,
                        labels=labels,
                        annotations=annotations,
                    ),
                    raw_payload=raw_payload,
                )
                db.add(alert)
                await db.flush()

                db.add(
                    IncidentAlert(
                        organization_id=LEGACY_ORG_ID,
                        incident_id=inc.id,
                        alert_id=alert.id,
                        correlation_reason="dependency_and_cluster_window",
                        correlation_score=95,
                    )
                )
                db.add(
                    AlertEvent(
                        organization_id=LEGACY_ORG_ID,
                        alert_id=alert.id,
                        incident_id=inc.id,
                        event_type="resolved" if astat == "resolved" else "received",
                        payload=raw_payload,
                        received_at=item["last_alert_at"],
                    )
                )

            db.add(
                IncidentTimeline(
                    organization_id=LEGACY_ORG_ID,
                    incident_id=inc.id,
                    actor_type="system",
                    action="incident_created",
                    comment="Incident opened by synthetic demo seeder (correlated alerts grouped).",
                    created_at=item["first_triggered_at"],
                )
            )
            if item.get("note"):
                db.add(
                    IncidentTimeline(
                        organization_id=LEGACY_ORG_ID,
                        incident_id=inc.id,
                        actor_user_id=item.get("acknowledged_by") or sre_user.id,
                        actor_type="user",
                        action="note_added",
                        comment=item["note"],
                        created_at=item["last_alert_at"],
                    )
                )
            print(f"Seeded demo incident #{inc.incident_number}: {inc.title}")

        if include_multi_tenant:
            await _seed_multi_tenant_escalation_dataset(db, now)

        await db.commit()
    await dispose_engine()


def generate_vapid_keys() -> None:
    """Generate ECDSA P-256 VAPID keypair in URL-safe base64 format."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    priv_num = private_key.private_numbers().private_value
    priv_bytes = priv_num.to_bytes(32, byteorder="big")
    pub_bytes = private_key.public_key().public_bytes(
        Encoding.X962,
        PublicFormat.UncompressedPoint,
    )
    priv_b64 = base64.urlsafe_b64encode(priv_bytes).rstrip(b"=").decode("ascii")
    pub_b64 = base64.urlsafe_b64encode(pub_bytes).rstrip(b"=").decode("ascii")
    # Also verify PEM serializability isn't broken
    _ = private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    print(f"VAPID_PUBLIC_KEY={pub_b64}")
    print(f"VAPID_PRIVATE_KEY={priv_b64}")


def main() -> None:
    parser = argparse.ArgumentParser(description="IntelliTriage management CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="Seed initial admin, team, services, rules & API key")
    seed_demo_parser = sub.add_parser(
        "seed-demo", help="Seed synthetic demo users, services, incidents & alerts"
    )
    seed_demo_parser.add_argument(
        "--multi-tenant",
        action="store_true",
        help="Also seed an isolated secondary demo organization with multi-step escalation data",
    )
    sub.add_parser("generate-vapid", help="Generate VAPID keys for Web Push")
    args = parser.parse_args()

    if args.command == "seed":
        asyncio.run(seed_database())
    elif args.command == "seed-demo":
        asyncio.run(seed_demo_data(include_multi_tenant=bool(args.multi_tenant)))
    elif args.command == "generate-vapid":
        generate_vapid_keys()


if __name__ == "__main__":
    main()
