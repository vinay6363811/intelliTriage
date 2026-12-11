"""Organization profile, settings, onboarding, team members & invitations routes."""

import uuid

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantContext, get_client_ip, get_tenant_context, require_tenant_roles
from app.core.rate_limit import rate_limiter
from app.core.ws_manager import ws_manager
from app.db.session import get_db
from app.schemas.organization import (
    OnboardingCompleteRequest,
    OnboardingCompleteResponse,
    OrganizationOut,
    OrganizationProfileUpdate,
    OrganizationSettingsUpdate,
)
from app.schemas.team import (
    MemberRoleUpdateRequest,
    OrganizationInvitationCreateRequest,
    OrganizationInvitationCreateResponse,
    OrganizationInvitationOut,
    OrganizationMemberOut,
)
from app.services.onboarding_service import (
    complete_company_onboarding,
    get_organization_by_id,
    skip_company_onboarding,
    update_organization_profile,
    update_organization_settings,
)
from app.services.team_service import (
    create_organization_invitation,
    list_organization_invitations,
    list_organization_members,
    remove_organization_member,
    revoke_organization_invitation,
    update_organization_member,
)

router = APIRouter(prefix="/organizations", tags=["organizations"])


@router.get("/current", response_model=OrganizationOut)
async def get_current_organization(
    tenant: TenantContext = Depends(get_tenant_context),
    db: AsyncSession = Depends(get_db),
) -> OrganizationOut:
    """Return profile and settings for the authenticated user's active organization."""
    return await get_organization_by_id(
        db,
        organization_id=tenant.organization_id,
        my_role=tenant.role,
    )


@router.patch("/current/profile", response_model=OrganizationOut)
async def update_current_organization_profile(
    payload: OrganizationProfileUpdate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> OrganizationOut:
    """Update company profile fields for the authenticated organization admin."""
    await rate_limiter.check(f"org_profile:{tenant.organization_id}", limit=20, window_seconds=60)
    return await update_organization_profile(
        db,
        organization_id=tenant.organization_id,
        payload=payload,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
        my_role=tenant.role,
    )


@router.patch("/current/settings", response_model=OrganizationOut)
async def update_current_organization_settings(
    payload: OrganizationSettingsUpdate,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> OrganizationOut:
    """Update organization operational settings for the authenticated organization admin."""
    await rate_limiter.check(f"org_settings:{tenant.organization_id}", limit=20, window_seconds=60)
    return await update_organization_settings(
        db,
        organization_id=tenant.organization_id,
        payload=payload,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
        my_role=tenant.role,
    )


@router.post("/current/onboarding/complete", response_model=OnboardingCompleteResponse)
async def complete_onboarding_route(
    payload: OnboardingCompleteRequest,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> OnboardingCompleteResponse:
    """Finalize initial company setup (team, service, retention/correlation & optional key)."""
    await rate_limiter.check(f"org_onboard:{tenant.organization_id}", limit=10, window_seconds=60)
    return await complete_company_onboarding(
        db,
        organization_id=tenant.organization_id,
        payload=payload,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
        my_role=tenant.role,
    )


@router.post("/current/onboarding/skip", response_model=OrganizationOut)
async def skip_onboarding_route(
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> OrganizationOut:
    """Mark initial company onboarding as completed without creating starter resources."""
    return await skip_company_onboarding(
        db,
        organization_id=tenant.organization_id,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
        my_role=tenant.role,
    )


@router.get("/current/members", response_model=list[OrganizationMemberOut])
async def list_members_route(
    tenant: TenantContext = Depends(require_tenant_roles("org_admin", "engineer")),
    db: AsyncSession = Depends(get_db),
) -> list[OrganizationMemberOut]:
    """List memberships scoped exclusively to the authenticated organization."""
    return await list_organization_members(db, organization_id=tenant.organization_id)


@router.patch("/current/members/{membership_id}", response_model=OrganizationMemberOut)
async def update_member_route(
    membership_id: uuid.UUID,
    payload: MemberRoleUpdateRequest,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> OrganizationMemberOut:
    """Change a member's organization role or active status with last-admin protection."""
    await rate_limiter.check(
        f"org_member_upd:{tenant.organization_id}", limit=30, window_seconds=60
    )
    updated, revoke_sessions = await update_organization_member(
        db,
        organization_id=tenant.organization_id,
        membership_id=membership_id,
        payload=payload,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )
    if revoke_sessions:
        await ws_manager.disconnect_user(
            updated.user_id,
            reason="Organization role or membership updated",
            organization_id=tenant.organization_id,
        )
    return updated


@router.delete("/current/members/{membership_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member_route(
    membership_id: uuid.UUID,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Remove an organization membership without affecting other organizations."""
    await rate_limiter.check(
        f"org_member_del:{tenant.organization_id}", limit=30, window_seconds=60
    )
    removed_user_id = await remove_organization_member(
        db,
        organization_id=tenant.organization_id,
        membership_id=membership_id,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )
    await ws_manager.disconnect_user(
        removed_user_id,
        reason="Removed from organization workspace",
        organization_id=tenant.organization_id,
    )


@router.get("/current/invitations", response_model=list[OrganizationInvitationOut])
async def list_invitations_route(
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> list[OrganizationInvitationOut]:
    """List invitations for the authenticated organization."""
    return await list_organization_invitations(db, organization_id=tenant.organization_id)


@router.post(
    "/current/invitations",
    response_model=OrganizationInvitationCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_invitation_route(
    payload: OrganizationInvitationCreateRequest,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> OrganizationInvitationCreateResponse:
    """Invite an employee email into the current organization with an expiring single-use token."""
    await rate_limiter.check(
        f"org_invite_create:{tenant.organization_id}",
        limit=25,
        window_seconds=900,
    )
    return await create_organization_invitation(
        db,
        organization_id=tenant.organization_id,
        payload=payload,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )


@router.delete("/current/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invitation_route(
    invitation_id: uuid.UUID,
    request: Request,
    tenant: TenantContext = Depends(require_tenant_roles("org_admin")),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Revoke a pending invitation inside the authenticated organization."""
    await revoke_organization_invitation(
        db,
        organization_id=tenant.organization_id,
        invitation_id=invitation_id,
        actor_user_id=tenant.user.id,
        actor_ip=get_client_ip(request),
    )
