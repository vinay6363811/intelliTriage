"""Phase D PostgreSQL E2E tests for org invitations, RBAC, isolation & org switching."""

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.rate_limit import rate_limiter
from app.core.security import create_access_token
from app.db.session import get_db
from app.main import app
from app.models.notification import AuditLog
from app.models.organization import (
    OrganizationInvitation,
    OrganizationMembership,
)


async def _register_verify_login(
    client: httpx.AsyncClient,
    *,
    company_name: str,
    email: str,
    admin_name: str,
    password: str,
) -> tuple[str, dict]:
    reg = await client.post(
        "/api/v1/auth/register-company",
        json={
            "company_name": company_name,
            "official_email": email,
            "admin_name": admin_name,
            "password": password,
        },
    )
    assert reg.status_code == 202, reg.text
    token = reg.json()["dev_verification_token"]
    assert token

    verify = await client.post("/api/v1/auth/verify-email", json={"token": token})
    assert verify.status_code == 200, verify.text

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    return login.json()["access_token"], login.json()


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_invitations_roles_last_admin_and_cross_org_isolation(
    pg_session_factory, monkeypatch
) -> None:
    """Verify two orgs' invitations, expired/reused/dup tokens, roles, last-admin & isolation."""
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
        ) as alpha_client, httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as beta_client, httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as anon_client:
            # 1. Setup Company Alpha & Company Beta
            alpha_jwt, alpha_login = await _register_verify_login(
                alpha_client,
                company_name="Alpha Engineering Co",
                email="alice@alpha-d.io",
                admin_name="Alice Alpha",
                password="AlphaStrong!Password1",
            )
            alpha_org_id = alpha_login["organization"]["id"]

            beta_jwt, beta_login = await _register_verify_login(
                beta_client,
                company_name="Beta Security Co",
                email="bob@beta-d.io",
                admin_name="Bob Beta",
                password="BetaStrong!Password1",
            )
            beta_org_id = beta_login["organization"]["id"]
            assert alpha_org_id != beta_org_id

            # 2. Last-admin protection on Alpha's sole org_admin
            alpha_members = await alpha_client.get(
                "/api/v1/organizations/current/members",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
            )
            assert alpha_members.status_code == 200
            alice_mem_id = alpha_members.json()[0]["id"]

            demote_last = await alpha_client.patch(
                f"/api/v1/organizations/current/members/{alice_mem_id}",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"role": "engineer"},
            )
            assert demote_last.status_code == 409

            deactivate_last = await alpha_client.patch(
                f"/api/v1/organizations/current/members/{alice_mem_id}",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"is_active": False},
            )
            assert deactivate_last.status_code == 409

            remove_last = await alpha_client.delete(
                f"/api/v1/organizations/current/members/{alice_mem_id}",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
            )
            assert remove_last.status_code == 409

            # 3. Invite an active existing member -> 409 Conflict
            dup_member_inv = await alpha_client.post(
                "/api/v1/organizations/current/invitations",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"email": "alice@alpha-d.io", "role": "engineer"},
            )
            assert dup_member_inv.status_code == 409

            # 4. Alpha invites Engineer E and Viewer V; Beta invites Member M
            inv_eng = await alpha_client.post(
                "/api/v1/organizations/current/invitations",
                headers={
                    "Authorization": f"Bearer {alpha_jwt}",
                    "X-Organization-ID": beta_org_id,  # spoof must be ignored
                },
                json={"email": "eng@alpha-d.io", "role": "engineer"},
            )
            assert inv_eng.status_code == 201
            eng_inv_id = inv_eng.json()["invitation"]["id"]
            eng_inv_token = inv_eng.json()["dev_invitation_token"]
            assert inv_eng.json()["email_sent"] is False
            assert inv_eng.json()["delivery_mode"] == "manual_dev_preview"

            # Duplicate pending invite for same email inside Alpha -> 409 Conflict
            dup_pending = await alpha_client.post(
                "/api/v1/organizations/current/invitations",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"email": "eng@alpha-d.io", "role": "viewer"},
            )
            assert dup_pending.status_code == 409

            # Same email invited into Beta IS allowed (different org)
            inv_same_email_beta = await beta_client.post(
                "/api/v1/organizations/current/invitations",
                headers={"Authorization": f"Bearer {beta_jwt}"},
                json={"email": "eng@alpha-d.io", "role": "viewer"},
            )
            assert inv_same_email_beta.status_code == 201
            beta_inv_id = inv_same_email_beta.json()["invitation"]["id"]
            beta_eng_token = inv_same_email_beta.json()["dev_invitation_token"]

            # Alpha also invites Viewer V cleanly
            inv_viewer = await alpha_client.post(
                "/api/v1/organizations/current/invitations",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"email": "viewer@alpha-d.io", "role": "viewer"},
            )
            assert inv_viewer.status_code == 201
            viewer_token = inv_viewer.json()["dev_invitation_token"]

            # 5. Cross-organization invitation & membership isolation
            # Alpha cannot see Beta's invitations or revoke Beta's invitation
            alpha_inv_list = await alpha_client.get(
                "/api/v1/organizations/current/invitations",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
            )
            assert alpha_inv_list.status_code == 200
            alpha_inv_ids = {i["id"] for i in alpha_inv_list.json()}
            assert beta_inv_id not in alpha_inv_ids
            assert eng_inv_id in alpha_inv_ids

            cross_revoke = await alpha_client.delete(
                f"/api/v1/organizations/current/invitations/{beta_inv_id}",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
            )
            assert cross_revoke.status_code == 404

            beta_members_list = await beta_client.get(
                "/api/v1/organizations/current/members",
                headers={"Authorization": f"Bearer {beta_jwt}"},
            )
            beta_admin_mem_id = beta_members_list.json()[0]["id"]

            cross_member_patch = await alpha_client.patch(
                f"/api/v1/organizations/current/members/{beta_admin_mem_id}",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"role": "viewer"},
            )
            assert cross_member_patch.status_code == 404

            cross_member_del = await alpha_client.delete(
                f"/api/v1/organizations/current/members/{beta_admin_mem_id}",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
            )
            assert cross_member_del.status_code == 404

            # 6. Expired & revoked invitation token handling
            inv_exp = await alpha_client.post(
                "/api/v1/organizations/current/invitations",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"email": "expired@alpha-d.io", "role": "viewer"},
            )
            assert inv_exp.status_code == 201
            exp_id = inv_exp.json()["invitation"]["id"]
            exp_tok = inv_exp.json()["dev_invitation_token"]
            async with pg_session_factory() as db_exp:
                await db_exp.execute(
                    update(OrganizationInvitation)
                    .where(OrganizationInvitation.id == uuid.UUID(exp_id))
                    .values(expires_at=datetime.now(UTC) - timedelta(minutes=10))
                )
                await db_exp.commit()
            assert (
                await anon_client.post(
                    "/api/v1/auth/invitations/preview", json={"token": exp_tok}
                )
            ).status_code == 401
            assert (
                await anon_client.post(
                    "/api/v1/auth/invitations/accept",
                    json={
                        "token": exp_tok,
                        "full_name": "Late User",
                        "password": "Strong!Password123",
                    },
                )
            ).status_code == 401

            # After expiration, re-inviting expired@alpha-d.io succeeds cleanly & can be revoked
            inv_reinvite = await alpha_client.post(
                "/api/v1/organizations/current/invitations",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"email": "expired@alpha-d.io", "role": "viewer"},
            )
            assert inv_reinvite.status_code == 201
            reinv_id = inv_reinvite.json()["invitation"]["id"]
            reinv_tok = inv_reinvite.json()["dev_invitation_token"]
            assert (
                await alpha_client.delete(
                    f"/api/v1/organizations/current/invitations/{reinv_id}",
                    headers={"Authorization": f"Bearer {alpha_jwt}"},
                )
            ).status_code == 204
            assert (
                await anon_client.post(
                    "/api/v1/auth/invitations/preview", json={"token": reinv_tok}
                )
            ).status_code == 401

            # 7. Accept Alpha Engineer & Viewer invitations cleanly (single-use!)
            prev_eng = await anon_client.post(
                "/api/v1/auth/invitations/preview", json={"token": eng_inv_token}
            )
            assert prev_eng.status_code == 200
            assert prev_eng.json()["existing_user_exists"] is False
            assert prev_eng.json()["organization_id"] == alpha_org_id

            acc_eng = await anon_client.post(
                "/api/v1/auth/invitations/accept",
                json={
                    "token": eng_inv_token,
                    "full_name": "Elena Engineer",
                    "password": "EngStrong!Password1",
                },
            )
            assert acc_eng.status_code == 200
            assert acc_eng.json()["linked_existing_user"] is False
            assert acc_eng.json()["role"] == "engineer"

            # Reusing accepted invitation token fails 401
            assert (
                await anon_client.post(
                    "/api/v1/auth/invitations/accept",
                    json={
                        "token": eng_inv_token,
                        "full_name": "Replay User",
                        "password": "EngStrong!Password1",
                    },
                )
            ).status_code == 401

            acc_viewer = await anon_client.post(
                "/api/v1/auth/invitations/accept",
                json={
                    "token": viewer_token,
                    "full_name": "Victor Viewer",
                    "password": "ViewerStrong!Password1",
                },
            )
            assert acc_viewer.status_code == 200

            # 8. Role permission enforcement across org_admin, engineer, viewer
            eng_login = await anon_client.post(
                "/api/v1/auth/login",
                json={"email": "eng@alpha-d.io", "password": "EngStrong!Password1"},
            )
            assert eng_login.status_code == 200
            eng_jwt = eng_login.json()["access_token"]
            assert eng_login.json()["organization"]["my_role"] == "engineer"

            viewer_login = await anon_client.post(
                "/api/v1/auth/login",
                json={"email": "viewer@alpha-d.io", "password": "ViewerStrong!Password1"},
            )
            assert viewer_login.status_code == 200
            viewer_jwt = viewer_login.json()["access_token"]
            assert viewer_login.json()["organization"]["my_role"] == "viewer"

            # Engineer CAN view members & triage, CANNOT manage invites/roles
            assert (
                await anon_client.get(
                    "/api/v1/organizations/current/members",
                    headers={"Authorization": f"Bearer {eng_jwt}"},
                )
            ).status_code == 200
            assert (
                await anon_client.post(
                    "/api/v1/organizations/current/invitations",
                    headers={"Authorization": f"Bearer {eng_jwt}"},
                    json={"email": "another@alpha-d.io", "role": "viewer"},
                )
            ).status_code == 403
            assert (
                await anon_client.patch(
                    "/api/v1/organizations/current/settings",
                    headers={"Authorization": f"Bearer {eng_jwt}"},
                    json={"correlation_window_seconds": 600},
                )
            ).status_code == 403

            # Viewer CANNOT view members, invitations, or trigger writes; CAN view current org
            assert (
                await anon_client.get(
                    "/api/v1/organizations/current",
                    headers={"Authorization": f"Bearer {viewer_jwt}"},
                )
            ).status_code == 200
            assert (
                await anon_client.get(
                    "/api/v1/organizations/current/members",
                    headers={"Authorization": f"Bearer {viewer_jwt}"},
                )
            ).status_code == 403
            assert (
                await anon_client.get(
                    "/api/v1/organizations/current/invitations",
                    headers={"Authorization": f"Bearer {viewer_jwt}"},
                )
            ).status_code == 403

            # User who does not belong to Beta cannot switch to Beta or forge Beta JWT
            switch_denied = await anon_client.post(
                "/api/v1/auth/switch-organization",
                headers={"Authorization": f"Bearer {viewer_jwt}"},
                json={"organization_id": beta_org_id},
            )
            assert switch_denied.status_code == 403
            forged_beta = create_access_token(
                subject=viewer_login.json()["user"]["id"],
                role="admin",
                email="viewer@alpha-d.io",
                org_id=beta_org_id,
                org_role="org_admin",
            )
            assert (
                await anon_client.get(
                    "/api/v1/organizations/current/members",
                    headers={"Authorization": f"Bearer {forged_beta}"},
                )
            ).status_code == 403

            # 9. Existing user Elena (eng@alpha-d.io) joins Beta using Beta's invitation
            # Wrong password fails 401; matching password links membership cleanly
            prev_existing = await anon_client.post(
                "/api/v1/auth/invitations/preview", json={"token": beta_eng_token}
            )
            assert prev_existing.status_code == 200
            assert prev_existing.json()["existing_user_exists"] is True

            assert (
                await anon_client.post(
                    "/api/v1/auth/invitations/accept",
                    json={"token": beta_eng_token, "password": "WrongPassword!123"},
                )
            ).status_code == 401

            acc_existing = await anon_client.post(
                "/api/v1/auth/invitations/accept",
                json={"token": beta_eng_token, "password": "EngStrong!Password1"},
            )
            assert acc_existing.status_code == 200
            assert acc_existing.json()["linked_existing_user"] is True
            assert acc_existing.json()["organization_id"] == beta_org_id
            assert acc_existing.json()["role"] == "viewer"

            # Elena can list both orgs & switch securely between Alpha (engineer) and Beta (viewer)
            my_orgs = await anon_client.get(
                "/api/v1/auth/organizations",
                headers={"Authorization": f"Bearer {eng_jwt}"},
            )
            assert my_orgs.status_code == 200
            assert {(o["id"], o["my_role"]) for o in my_orgs.json()} == {
                (alpha_org_id, "engineer"),
                (beta_org_id, "viewer"),
            }

            switched = await anon_client.post(
                "/api/v1/auth/switch-organization",
                headers={"Authorization": f"Bearer {eng_jwt}", "Origin": "http://localhost:5173"},
                json={"organization_id": beta_org_id},
            )
            assert switched.status_code == 200
            eng_beta_jwt = switched.json()["access_token"]
            assert switched.json()["organization"]["id"] == beta_org_id
            assert switched.json()["organization"]["my_role"] == "viewer"
            assert switched.json()["user"]["role"] == "viewer"

            # In Beta (viewer), Elena cannot read Beta members (403)
            assert (
                await anon_client.get(
                    "/api/v1/organizations/current/members",
                    headers={"Authorization": f"Bearer {eng_beta_jwt}"},
                )
            ).status_code == 403

            # 10. Promote Victor to org_admin, demote again while keeping Alice protected
            members_alpha_now = (
                await alpha_client.get(
                    "/api/v1/organizations/current/members",
                    headers={"Authorization": f"Bearer {alpha_jwt}"},
                )
            ).json()
            eng_mem_id = next(m["id"] for m in members_alpha_now if m["email"] == "eng@alpha-d.io")
            viewer_mem_id = next(
                m["id"] for m in members_alpha_now if m["email"] == "viewer@alpha-d.io"
            )

            promote_res = await alpha_client.patch(
                f"/api/v1/organizations/current/members/{viewer_mem_id}",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"role": "org_admin"},
            )
            assert promote_res.status_code == 200
            assert promote_res.json()["role"] == "org_admin"

            # With 2 org_admins, demoting Victor back to engineer succeeds
            demote_res = await alpha_client.patch(
                f"/api/v1/organizations/current/members/{viewer_mem_id}",
                headers={"Authorization": f"Bearer {alpha_jwt}"},
                json={"role": "engineer"},
            )
            assert demote_res.status_code == 200

            # Remove Elena from Beta -> Beta denied (403) while Alpha access STILL works (200)
            beta_members_now = (
                await beta_client.get(
                    "/api/v1/organizations/current/members",
                    headers={"Authorization": f"Bearer {beta_jwt}"},
                )
            ).json()
            elena_beta_mem_id = next(
                m["id"] for m in beta_members_now if m["email"] == "eng@alpha-d.io"
            )
            del_elena_beta = await beta_client.delete(
                f"/api/v1/organizations/current/members/{elena_beta_mem_id}",
                headers={"Authorization": f"Bearer {beta_jwt}"},
            )
            assert del_elena_beta.status_code == 204

            # Elena can no longer access Beta or switch to Beta, yet Alpha remains active!
            assert (
                await anon_client.post(
                    "/api/v1/auth/switch-organization",
                    headers={"Authorization": f"Bearer {eng_jwt}"},
                    json={"organization_id": beta_org_id},
                )
            ).status_code == 403
            assert (
                await anon_client.get(
                    "/api/v1/organizations/current/members",
                    headers={"Authorization": f"Bearer {eng_jwt}"},
                )
            ).status_code == 200
            assert eng_mem_id

        # 11. Verify AuditLog actions recorded in Postgres
        async with pg_session_factory() as check_db:
            actions = set(
                (await check_db.execute(select(AuditLog.action))).scalars().all()
            )
            assert "organization.invitation_created" in actions
            assert "organization.invitation_revoked" in actions
            assert "organization.invitation_accepted" in actions
            assert "organization.member_role_changed" in actions
            assert "organization.member_removed" in actions
            assert "auth.organization_switched" in actions

            elena_memberships = (
                await check_db.execute(
                    select(OrganizationMembership)
                    .join(OrganizationMembership.user)
                    .where(OrganizationMembership.organization_id == uuid.UUID(beta_org_id))
                )
            ).scalars().all()
            assert len(elena_memberships) == 1  # only Bob Admin remains in Beta
    finally:
        app.dependency_overrides.clear()
        await rate_limiter.reset()
