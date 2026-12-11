"""CLI helper for seeding initial data and generating VAPID keys."""

import argparse
import asyncio
import base64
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
from app.core.security import generate_api_key, hash_password
from app.db.session import dispose_engine, get_session_factory
from app.models.alert import Alert, AlertEvent
from app.models.incident import CorrelationRule, Incident, IncidentAlert, IncidentTimeline
from app.models.notification import ApiKey
from app.models.service import Service, ServiceDependency
from app.models.user import Team, TeamMember, User
from app.services.deduplication_service import (
    compute_canonical_fingerprint,
    compute_dedup_key,
    compute_payload_hash,
)


async def seed_database() -> None:
    """Idempotently seed admin user, Core SRE team, sample services, rules, and ingestion key."""
    settings = get_settings()
    factory = get_session_factory()
    async with factory() as db:
        email = settings.BOOTSTRAP_ADMIN_EMAIL.strip().lower()
        user_res = await db.execute(select(User).where(User.email == email))
        admin = user_res.scalar_one_or_none()
        if admin is None:
            admin = User(
                email=email,
                full_name=settings.BOOTSTRAP_ADMIN_NAME,
                password_hash=hash_password(settings.BOOTSTRAP_ADMIN_PASSWORD),
                role="admin",
                is_active=True,
            )
            db.add(admin)
            await db.flush()
            print(f"Created admin user: {email}")
        else:
            print(f"Admin user already exists: {email}")

        team_res = await db.execute(select(Team).where(Team.slug == "core-sre"))
        team = team_res.scalar_one_or_none()
        if team is None:
            team = Team(
                name="Core SRE",
                slug="core-sre",
                description="Primary on-call reliability engineering team",
            )
            db.add(team)
            await db.flush()
            db.add(TeamMember(team_id=team.id, user_id=admin.id, team_role="lead"))

        sample_services = [
            ("checkout-api", "Checkout API", "P1"),
            ("payments-worker", "Payments Worker", "P1"),
            ("postgres-primary", "PostgreSQL Primary", "P1"),
            ("intellitriage-api", "IntelliTriage Platform", "P2"),
        ]
        checkout_svc_id = None
        postgres_svc_id = None
        for slug, name, sev in sample_services:
            res = await db.execute(select(Service).where(Service.slug == slug))
            svc = res.scalar_one_or_none()
            if svc is None:
                svc = Service(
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
                    .where(ServiceDependency.service_id == checkout_svc_id)
                    .where(ServiceDependency.depends_on_service_id == postgres_svc_id)
                )
            ).scalar_one_or_none()
            if dep_exists is None:
                db.add(
                    ServiceDependency(
                        service_id=checkout_svc_id,
                        depends_on_service_id=postgres_svc_id,
                        dependency_type="hard",
                    )
                )

        rule_res = await db.execute(
            select(CorrelationRule).where(CorrelationRule.name == "Group Prod Service Outages")
        )
        if rule_res.scalar_one_or_none() is None:
            db.add(
                CorrelationRule(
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
            select(ApiKey).where(ApiKey.name == "Prometheus Alertmanager Dev")
        )
        if key_res.scalar_one_or_none() is None:
            plaintext, prefix, digest = generate_api_key()
            db.add(
                ApiKey(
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


async def seed_demo_data() -> None:
    """Idempotently populate synthetic demo users, dependency graph, incidents, and alerts."""
    if get_settings().is_production:
        raise RuntimeError("Refusing to seed synthetic demo credentials when APP_ENV=production")
    await seed_database()
    factory = get_session_factory()
    now = datetime.now(UTC)

    async with factory() as db:
        team = (await db.execute(select(Team).where(Team.slug == "core-sre"))).scalar_one()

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
                    is_active=True,
                )
                db.add(u)
                await db.flush()
                db.add(TeamMember(team_id=team.id, user_id=u.id, team_role="member"))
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
                await db.execute(select(Service).where(Service.slug == slug))
            ).scalar_one_or_none()
            if svc is None:
                svc = Service(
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
                    .where(ServiceDependency.service_id == child_id)
                    .where(ServiceDependency.depends_on_service_id == parent_id)
                )
            ).scalar_one_or_none()
            if existing_dep is None:
                db.add(
                    ServiceDependency(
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
                    select(Incident).where(Incident.correlation_key == item["correlation_key"])
                )
            ).scalar_one_or_none()
            if existing_inc is not None:
                continue

            firing_cnt = sum(1 for a in item["alerts"] if a[2] == "firing")
            total_occ = sum(int(a[4]) for a in item["alerts"])
            inc = Incident(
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
                        incident_id=inc.id,
                        alert_id=alert.id,
                        correlation_reason="dependency_and_cluster_window",
                        correlation_score=95,
                    )
                )
                db.add(
                    AlertEvent(
                        alert_id=alert.id,
                        incident_id=inc.id,
                        event_type="resolved" if astat == "resolved" else "received",
                        payload=raw_payload,
                        received_at=item["last_alert_at"],
                    )
                )

            db.add(
                IncidentTimeline(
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
                        incident_id=inc.id,
                        actor_user_id=item.get("acknowledged_by") or sre_user.id,
                        actor_type="user",
                        action="note_added",
                        comment=item["note"],
                        created_at=item["last_alert_at"],
                    )
                )
            print(f"Seeded demo incident #{inc.incident_number}: {inc.title}")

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
    sub.add_parser("seed-demo", help="Seed synthetic demo users, services, incidents & alerts")
    sub.add_parser("generate-vapid", help="Generate VAPID keys for Web Push")
    args = parser.parse_args()

    if args.command == "seed":
        asyncio.run(seed_database())
    elif args.command == "seed-demo":
        asyncio.run(seed_demo_data())
    elif args.command == "generate-vapid":
        generate_vapid_keys()


if __name__ == "__main__":
    main()
