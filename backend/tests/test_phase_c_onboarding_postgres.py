"""Phase C PostgreSQL E2E tests for multi-company registration, verification & onboarding."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.core.rate_limit import rate_limiter
from app.core.security import create_access_token, hash_password
from app.db.session import get_db
from app.main import app
from app.models.notification import ApiKey, AuditLog
from app.models.organization import (
    LEGACY_ORG_ID,
    CompanyRegistration,
    Organization,
    OrganizationMembership,
)
from app.models.service import Service
from app.models.user import Team, User
from app.services import onboarding_service


async def _register_and_verify_company(
    client: httpx.AsyncClient,
    *,
    company_name: str,
    official_email: str,
    admin_name: str,
    password: str,
    industry: str = "SaaS",
) -> tuple[str, dict]:
    reg = await client.post(
        "/api/v1/auth/register-company",
        json={
            "company_name": company_name,
            "official_email": official_email,
            "admin_name": admin_name,
            "password": password,
            "industry": industry,
            "company_size": "51-200",
            "timezone": "UTC",
        },
    )
    assert reg.status_code == 202, reg.text
    reg_body = reg.json()
    assert reg_body["email_sent"] is False
    assert reg_body["delivery_mode"] == "manual_dev_preview"
    raw_token = reg_body["dev_verification_token"]
    assert raw_token

    # Unverified account cannot log in yet
    unverified_login = await client.post(
        "/api/v1/auth/login",
        json={"email": official_email, "password": password},
    )
    assert unverified_login.status_code == 401

    verify = await client.post("/api/v1/auth/verify-email", json={"token": raw_token})
    assert verify.status_code == 200, verify.text
    return raw_token, verify.json()


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_two_independent_company_registrations_isolation_and_preservation(
    pg_session_factory, monkeypatch
) -> None:
    """Register two independent companies, complete onboarding, verify isolation & Default Org."""
    await rate_limiter.reset()
    settings = get_settings()
    monkeypatch.setattr(settings, "APP_ENV", "development")
    monkeypatch.setattr(settings, "SMTP_HOST", "")

    # Preserve an existing seeded admin user in Default Organization
    default_pw = "DefaultOrgAdmin!123"
    async with pg_session_factory() as seed_db:
        legacy_admin = User(
            email="admin@intellitriage.local",
            full_name="Legacy Platform Admin",
            password_hash=hash_password(default_pw),
            role="admin",
            default_organization_id=LEGACY_ORG_ID,
            is_active=True,
        )
        seed_db.add(legacy_admin)
        await seed_db.flush()
        seed_db.add(
            OrganizationMembership(
                organization_id=LEGACY_ORG_ID,
                user_id=legacy_admin.id,
                role="org_admin",
                is_active=True,
            )
        )
        await seed_db.commit()

    async def _pg_get_db():
        async with pg_session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _pg_get_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as alpha_client, httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as beta_client:
            # 1. Register & verify Company Alpha
            alpha_token, alpha_verify = await _register_and_verify_company(
                alpha_client,
                company_name="Alpha Telemetry Inc",
                official_email="founder@alpha.io",
                admin_name="Alpha Admin",
                password="AlphaStrong!Password1",
                industry="FinTech",
            )
            alpha_org_id = alpha_verify["organization"]["id"]
            assert alpha_verify["organization"]["my_role"] == "org_admin"
            assert alpha_verify["organization"]["onboarding_completed"] is False

            # Verification token is single-use
            replay_verify = await alpha_client.post(
                "/api/v1/auth/verify-email", json={"token": alpha_token}
            )
            assert replay_verify.status_code == 401

            # Duplicate company name/slug rejection (409)
            dup_company = await alpha_client.post(
                "/api/v1/auth/register-company",
                json={
                    "company_name": "Alpha Telemetry Inc",
                    "official_email": "other@alpha-clone.io",
                    "admin_name": "Clone Admin",
                    "password": "AlphaStrong!Password1",
                },
            )
            assert dup_company.status_code == 409

            # Duplicate email anti-enumeration (uniform 202 with NO dev token or leak)
            dup_email = await alpha_client.post(
                "/api/v1/auth/register-company",
                json={
                    "company_name": "Unrelated Brand New Co",
                    "official_email": "founder@alpha.io",
                    "admin_name": "Probe User",
                    "password": "AlphaStrong!Password1",
                },
            )
            assert dup_email.status_code == 202
            assert dup_email.json()["dev_verification_token"] is None
            assert dup_email.json()["company_slug"] is None

            # 2. Register & verify Company Beta
            _, beta_verify = await _register_and_verify_company(
                beta_client,
                company_name="Beta Cloud Systems",
                official_email="ops@beta.io",
                admin_name="Beta Admin",
                password="BetaStrong!Password1",
                industry="Cloud Infra",
            )
            beta_org_id = beta_verify["organization"]["id"]
            assert alpha_org_id != beta_org_id
            assert beta_org_id != str(LEGACY_ORG_ID)

            # 3. Log in Alpha & Beta independently
            alpha_login = await alpha_client.post(
                "/api/v1/auth/login",
                json={"email": "founder@alpha.io", "password": "AlphaStrong!Password1"},
            )
            assert alpha_login.status_code == 200
            alpha_body = alpha_login.json()
            alpha_jwt = alpha_body["access_token"]
            assert alpha_body["organization"]["id"] == alpha_org_id
            assert alpha_body["organization"]["onboarding_completed"] is False

            beta_login = await beta_client.post(
                "/api/v1/auth/login",
                json={"email": "ops@beta.io", "password": "BetaStrong!Password1"},
            )
            assert beta_login.status_code == 200
            beta_body = beta_login.json()
            beta_jwt = beta_body["access_token"]
            assert beta_body["organization"]["id"] == beta_org_id

            # Existing Default Organization admin login preserved intact
            legacy_login = await httpx.AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
            ).post(
                "/api/v1/auth/login",
                json={"email": "admin@intellitriage.local", "password": default_pw},
            )
            assert legacy_login.status_code == 200
            assert legacy_login.json()["organization"]["id"] == str(LEGACY_ORG_ID)
            assert legacy_login.json()["organization"]["onboarding_completed"] is True

            # 4. Complete Alpha Onboarding -> creates starter team, service, API key
            onboard_res = await alpha_client.post(
                "/api/v1/organizations/current/onboarding/complete",
                headers={
                    "Authorization": f"Bearer {alpha_jwt}",
                    "X-Organization-ID": beta_org_id,  # malicious spoof header must be ignored
                },
                json={
                    "industry": "Digital Payments",
                    "company_size": "51-200",
                    "primary_region": "eu-west-1",
                    "timezone": "Europe/London",
                    "initial_team_name": "Alpha SRE",
                    "initial_service_name": "Alpha Ledger",
                    "initial_service_severity": "P1",
                    "correlation_window_seconds": 900,
                    "auto_resolve_grace_seconds": 45,
                    "generate_initial_api_key": True,
                },
            )
            assert onboard_res.status_code == 200, onboard_res.text
            onboard_body = onboard_res.json()
            assert onboard_body["organization"]["id"] == alpha_org_id
            assert onboard_body["organization"]["onboarding_completed"] is True
            assert onboard_body["created_team_slug"] == "alpha-sre"
            assert onboard_body["created_service_slug"] == "alpha-ledger"
            alpha_webhook_key = onboard_body["initial_api_key_plaintext"]
            assert alpha_webhook_key.startswith("itk_")

            # 5. Cross-organization access denial & TenantContext isolation
            # Alpha viewing current org still sees ONLY Alpha even with beta query/header spoofing
            spoof_org_get = await alpha_client.get(
                f"/api/v1/organizations/current?organization_id={beta_org_id}",
                headers={
                    "Authorization": f"Bearer {alpha_jwt}",
                    "X-Organization-ID": beta_org_id,
                },
            )
            assert spoof_org_get.status_code == 200
            assert spoof_org_get.json()["id"] == alpha_org_id

            # Beta lists services -> Alpha's service is NOT visible in Beta
            beta_svcs = await beta_client.get(
                "/api/v1/services",
                headers={"Authorization": f"Bearer {beta_jwt}"},
            )
            assert beta_svcs.status_code == 200
            assert [s["slug"] for s in beta_svcs.json()] == []

            # JWT tampering with Beta org_id signed for Alpha user is rejected 403
            forged_jwt = create_access_token(
                subject=alpha_body["user"]["id"],
                role="admin",
                email="founder@alpha.io",
                org_id=beta_org_id,
                org_role="org_admin",
            )
            forged_res = await alpha_client.get(
                "/api/v1/organizations/current",
                headers={"Authorization": f"Bearer {forged_jwt}"},
            )
            assert forged_res.status_code == 403

            # Beta admin updates profile & settings, skips onboarding
            beta_skip = await beta_client.post(
                "/api/v1/organizations/current/onboarding/skip",
                headers={"Authorization": f"Bearer {beta_jwt}"},
            )
            assert beta_skip.status_code == 200
            assert beta_skip.json()["onboarding_completed"] is True

            beta_profile = await beta_client.patch(
                "/api/v1/organizations/current/profile",
                headers={"Authorization": f"Bearer {beta_jwt}"},
                json={
                    "name": "Beta Cloud Global",
                    "support_email": "noc@beta.io",
                    "website": "https://beta.io",
                },
            )
            assert beta_profile.status_code == 200
            assert beta_profile.json()["name"] == "Beta Cloud Global"
            assert beta_profile.json()["profile"]["support_email"] == "noc@beta.io"

            beta_settings = await beta_client.patch(
                "/api/v1/organizations/current/settings",
                headers={"Authorization": f"Bearer {beta_jwt}"},
                json={"correlation_window_seconds": 1200, "alert_retention_days": 90},
            )
            assert beta_settings.status_code == 200
            assert beta_settings.json()["settings"]["correlation_window_seconds"] == 1200

            # Viewer/engineer user inside Alpha cannot modify org profile or settings (403)
            viewer_create = await alpha_client.post(
                "/api/v1/users",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={
                    "email": "viewer@alpha.io",
                    "full_name": "Alpha Viewer",
                    "password": "ViewerStrong!Password1",
                    "role": "viewer",
                },
            )
            assert viewer_create.status_code == 201
            viewer_login = await httpx.AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
            ).post(
                "/api/v1/auth/login",
                json={"email": "viewer@alpha.io", "password": "ViewerStrong!Password1"},
            )
            assert viewer_login.status_code == 200
            viewer_jwt = viewer_login.json()["access_token"]
            viewer_patch = await alpha_client.patch(
                "/api/v1/organizations/current/profile",
                headers={"Authorization": f"Bearer {viewer_jwt}"},
                json={"name": "Hijacked Name"},
            )
            assert viewer_patch.status_code == 403

            # 6. Refresh token rotation + logout
            refresh_res = await alpha_client.post(
                "/api/v1/auth/refresh",
                headers={"Origin": "http://localhost:5173"},
            )
            assert refresh_res.status_code == 200
            assert refresh_res.json()["organization"]["id"] == alpha_org_id

            logout_res = await alpha_client.post(
                "/api/v1/auth/logout",
                headers={"Origin": "http://localhost:5173"},
            )
            assert logout_res.status_code == 204

            post_logout_refresh = await alpha_client.post(
                "/api/v1/auth/refresh",
                headers={"Origin": "http://localhost:5173"},
            )
            assert post_logout_refresh.status_code == 401

        # Verify Postgres records cleanly across all tables
        async with pg_session_factory() as check_db:
            orgs = (await check_db.execute(select(Organization))).scalars().all()
            assert len(orgs) == 3  # Default + Alpha + Beta
            teams_alpha = (
                await check_db.execute(
                    select(func.count(Team.id)).where(Team.organization_id == alpha_org_id)
                )
            ).scalar_one()
            svcs_alpha = (
                await check_db.execute(
                    select(func.count(Service.id)).where(Service.organization_id == alpha_org_id)
                )
            ).scalar_one()
            keys_alpha = (
                await check_db.execute(
                    select(func.count(ApiKey.id)).where(ApiKey.organization_id == alpha_org_id)
                )
            ).scalar_one()
            audits = (await check_db.execute(select(func.count(AuditLog.id)))).scalar_one()
            assert teams_alpha == 1
            assert svcs_alpha == 1
            assert keys_alpha == 1
            assert audits >= 5
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_password_reset_cycle_expiration_and_suspended_org_denial(
    pg_session_factory, monkeypatch
) -> None:
    """Verify full password reset lifecycle, token expiration, and suspended org login denial."""
    await rate_limiter.reset()
    settings = get_settings()
    monkeypatch.setattr(settings, "APP_ENV", "development")
    monkeypatch.setattr(settings, "SMTP_HOST", "")

    async def _pg_get_db():
        async with pg_session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _pg_get_db
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            _, verified = await _register_and_verify_company(
                client,
                company_name="Gamma Security Ltd",
                official_email="sec@gamma.io",
                admin_name="Gamma Admin",
                password="OldPassword!1234",
            )
            gamma_org_id = verified["organization"]["id"]

            # Login with initial password so refresh cookie exists
            login1 = await client.post(
                "/api/v1/auth/login",
                json={"email": "sec@gamma.io", "password": "OldPassword!1234"},
            )
            assert login1.status_code == 200
            gamma_jwt = login1.json()["access_token"]

            # Mock outbound SMTP delivery to capture reset token without ever leaking in HTTP
            captured_tokens: list[str] = []
            from app.services.email_service import EmailDeliveryResult

            async def _fake_smtp_send(*, recipient: str, reset_token: str) -> EmailDeliveryResult:
                captured_tokens.append(reset_token)
                return EmailDeliveryResult(
                    sent=True,
                    provider="smtp",
                    mode="smtp",
                    message="Sent",
                )

            monkeypatch.setattr(settings, "SMTP_HOST", "smtp.gamma.test")
            monkeypatch.setattr(onboarding_service, "send_password_reset_email", _fake_smtp_send)

            req_reset = await client.post(
                "/api/v1/auth/password-reset/request",
                json={"email": "sec@gamma.io"},
            )
            assert req_reset.status_code == 202
            assert len(captured_tokens) == 1
            raw_reset_token = captured_tokens[0]
            assert raw_reset_token not in req_reset.text

            # Confirm reset -> revokes existing refresh tokens + updates password
            confirm_res = await client.post(
                "/api/v1/auth/password-reset/confirm",
                json={"token": raw_reset_token, "new_password": "BrandNew!Password567"},
            )
            assert confirm_res.status_code == 204

            # Replay of used reset token fails
            replay_reset = await client.post(
                "/api/v1/auth/password-reset/confirm",
                json={"token": raw_reset_token, "new_password": "Another!Password890"},
            )
            assert replay_reset.status_code == 401

            # Old password fails, previous refresh session revoked, new password works
            old_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "sec@gamma.io", "password": "OldPassword!1234"},
            )
            assert old_login.status_code == 401

            revoked_refresh = await client.post(
                "/api/v1/auth/refresh",
                headers={"Origin": "http://localhost:5173"},
            )
            assert revoked_refresh.status_code == 401

            new_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "sec@gamma.io", "password": "BrandNew!Password567"},
            )
            assert new_login.status_code == 200
            gamma_jwt = new_login.json()["access_token"]

            # Suspend Gamma Organization -> login, /me, and password reset all denied 403
            async with pg_session_factory() as suspend_db:
                await suspend_db.execute(
                    update(Organization)
                    .where(Organization.id == gamma_org_id)
                    .values(status="suspended")
                )
                await suspend_db.commit()

            suspended_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "sec@gamma.io", "password": "BrandNew!Password567"},
            )
            assert suspended_login.status_code == 403

            suspended_me = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {gamma_jwt}"},
            )
            assert suspended_me.status_code == 403

            # Expired registration verification token returns 401 and marks expired
            monkeypatch.setattr(settings, "SMTP_HOST", "")
            reg_exp = await client.post(
                "/api/v1/auth/register-company",
                json={
                    "company_name": "Delta Expired Co",
                    "official_email": "exp@delta.io",
                    "admin_name": "Delta Admin",
                    "password": "DeltaStrong!Password1",
                },
            )
            assert reg_exp.status_code == 202
            exp_tok = reg_exp.json()["dev_verification_token"]
            async with pg_session_factory() as exp_db:
                await exp_db.execute(
                    update(CompanyRegistration)
                    .where(CompanyRegistration.official_email == "exp@delta.io")
                    .values(expires_at=datetime.now(UTC) - timedelta(minutes=5))
                )
                await exp_db.commit()
            exp_verify = await client.post("/api/v1/auth/verify-email", json={"token": exp_tok})
            assert exp_verify.status_code == 401
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()
