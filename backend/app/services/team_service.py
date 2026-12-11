"""Organization-scoped team membership, expiring invitation lifecycle & org switching."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

import structlog
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.core.config import get_settings
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
    UnauthorizedError,
    ValidationFailedError,
)
from app.core.security import (
    create_access_token,
    generate_opaque_token,
    hash_password,
    hash_token,
    normalize_org_role,
    to_legacy_user_role,
    validate_password_strength,
    verify_password,
)
from app.models.notification import PushSubscription
from app.models.organization import (
    Organization,
    OrganizationInvitation,
    OrganizationMembership,
)
from app.models.user import RefreshToken, TeamMember, User
from app.schemas.organization import OrganizationSummaryOut
from app.schemas.team import (
    InvitationAcceptResponse,
    InvitationPreviewResponse,
    MemberRoleUpdateRequest,
    OrganizationInvitationCreateRequest,
    OrganizationInvitationCreateResponse,
    OrganizationInvitationOut,
    OrganizationMemberOut,
    OrgRoleLiteral,
)
from app.services.audit_service import record_audit_log
from app.services.email_service import send_member_invitation_email
from app.services.onboarding_service import serialize_org_summary

logger = structlog.get_logger(__name__)


async def _acquire_pg_lock(db: AsyncSession, key: str) -> None:
    try:
        bind = db.get_bind()
    except Exception:
        bind = None
    if bind is not None and getattr(bind.dialect, "name", "") == "postgresql":
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))").bindparams(lock_key=key)
        )


def _as_org_role(role: str) -> OrgRoleLiteral:
    normalized = normalize_org_role(role, strict=True)
    return cast(OrgRoleLiteral, normalized)


def _serialize_member(membership: OrganizationMembership, user: User) -> OrganizationMemberOut:
    return OrganizationMemberOut(
        id=membership.id,
        user_id=user.id,
        organization_id=membership.organization_id,
        email=user.email,
        full_name=user.full_name,
        role=_as_org_role(membership.role),
        is_active=membership.is_active,
        user_is_active=user.is_active,
        invited_by=membership.invited_by,
        joined_at=membership.joined_at,
        last_login_at=user.last_login_at,
        created_at=membership.created_at,
        updated_at=membership.updated_at,
    )


def _serialize_invitation(
    invitation: OrganizationInvitation,
    *,
    invited_by_email: str | None = None,
    effective_status: str | None = None,
) -> OrganizationInvitationOut:
    return OrganizationInvitationOut(
        id=invitation.id,
        organization_id=invitation.organization_id,
        email=invitation.email,
        role=_as_org_role(invitation.role),
        status=effective_status or invitation.status,
        invited_by=invitation.invited_by,
        invited_by_email=invited_by_email,
        accepted_by=invitation.accepted_by,
        expires_at=invitation.expires_at,
        accepted_at=invitation.accepted_at,
        revoked_at=invitation.revoked_at,
        created_at=invitation.created_at,
    )


async def list_organization_members(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
) -> list[OrganizationMemberOut]:
    """List memberships scoped strictly to `organization_id`."""
    rows = (
        await db.execute(
            select(OrganizationMembership, User)
            .join(User, User.id == OrganizationMembership.user_id)
            .where(OrganizationMembership.organization_id == organization_id)
            .order_by(User.full_name.asc(), OrganizationMembership.created_at.asc())
        )
    ).all()
    return [_serialize_member(membership, user) for membership, user in rows]


async def update_organization_member(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    membership_id: uuid.UUID,
    payload: MemberRoleUpdateRequest,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> tuple[OrganizationMemberOut, bool]:
    """Update member role or active flag with strict last-admin protection & org isolation."""
    await _acquire_pg_lock(db, f"org_admins:{organization_id}")

    membership = (
        await db.execute(
            select(OrganizationMembership)
            .options(selectinload(OrganizationMembership.user))
            .where(OrganizationMembership.id == membership_id)
            .where(OrganizationMembership.organization_id == organization_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if membership is None or membership.user is None:
        raise NotFoundError("Member not found in organization")

    target_user = membership.user
    target_role = normalize_org_role(payload.role, strict=True) if payload.role else None
    will_lose_org_admin = (
        membership.role == "org_admin"
        and membership.is_active
        and (
            (target_role is not None and target_role != "org_admin")
            or payload.is_active is False
        )
    )
    if will_lose_org_admin:
        other_admins = int(
            (
                await db.execute(
                    select(func.count(OrganizationMembership.id))
                    .where(OrganizationMembership.organization_id == organization_id)
                    .where(OrganizationMembership.role == "org_admin")
                    .where(OrganizationMembership.is_active.is_(True))
                    .where(OrganizationMembership.id != membership.id)
                )
            ).scalar_one()
        )
        if other_admins == 0:
            raise ConflictError(
                "Cannot demote, deactivate, or remove the last active organization administrator"
            )

    if actor_user_id == target_user.id and payload.is_active is False:
        raise ConflictError("Administrators cannot deactivate their own membership")

    now = datetime.now(UTC)
    changes: dict[str, object] = {"user_id": str(target_user.id), "email": target_user.email}
    revoke_sessions = False
    action = "organization.member_updated"

    if target_role is not None and target_role != membership.role:
        changes["role"] = {"from": membership.role, "to": target_role}
        membership.role = target_role
        action = "organization.member_role_changed"
        revoke_sessions = True
        # Sync legacy user.role only for default org so multi-org accounts remain untouched
        if target_user.default_organization_id == organization_id:
            target_user.role = to_legacy_user_role(target_role)

    if payload.is_active is not None and payload.is_active != membership.is_active:
        changes["is_active"] = {"from": membership.is_active, "to": payload.is_active}
        membership.is_active = payload.is_active
        revoke_sessions = True
        if payload.is_active is False:
            await db.execute(
                update(PushSubscription)
                .where(PushSubscription.user_id == target_user.id)
                .where(PushSubscription.organization_id == organization_id)
                .where(PushSubscription.is_active.is_(True))
                .values(is_active=False)
            )

    if revoke_sessions:
        await db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == target_user.id)
            .where(RefreshToken.organization_id == organization_id)
            .where(RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        changes["org_sessions_revoked"] = True

    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action=action,
        resource_type="organization_membership",
        resource_id=str(membership.id),
        changes=changes,
        organization_id=organization_id,
    )
    await db.commit()
    await db.refresh(membership)
    return _serialize_member(membership, target_user), revoke_sessions


async def remove_organization_member(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    membership_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> uuid.UUID:
    """Remove a user's membership from this organization only, preserving multi-org accounts."""
    await _acquire_pg_lock(db, f"org_admins:{organization_id}")

    membership = (
        await db.execute(
            select(OrganizationMembership)
            .options(selectinload(OrganizationMembership.user))
            .where(OrganizationMembership.id == membership_id)
            .where(OrganizationMembership.organization_id == organization_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if membership is None or membership.user is None:
        raise NotFoundError("Member not found in organization")

    target_user = membership.user
    if membership.role == "org_admin" and membership.is_active:
        other_admins = int(
            (
                await db.execute(
                    select(func.count(OrganizationMembership.id))
                    .where(OrganizationMembership.organization_id == organization_id)
                    .where(OrganizationMembership.role == "org_admin")
                    .where(OrganizationMembership.is_active.is_(True))
                    .where(OrganizationMembership.id != membership.id)
                )
            ).scalar_one()
        )
        if other_admins == 0:
            raise ConflictError(
                "Cannot demote, deactivate, or remove the last active organization administrator"
            )

    if actor_user_id == target_user.id:
        raise ConflictError("Administrators cannot remove their own active membership")

    now = datetime.now(UTC)
    removed_user_id = target_user.id
    removed_email = target_user.email
    removed_role = membership.role
    removed_membership_id = membership.id

    await db.execute(
        delete(TeamMember)
        .where(TeamMember.user_id == removed_user_id)
        .where(TeamMember.organization_id == organization_id)
    )
    await db.execute(
        delete(PushSubscription)
        .where(PushSubscription.user_id == removed_user_id)
        .where(PushSubscription.organization_id == organization_id)
    )
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == removed_user_id)
        .where(RefreshToken.organization_id == organization_id)
        .where(RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    await db.delete(membership)
    await db.flush()

    if target_user.default_organization_id == organization_id:
        fallback_org_id = (
            await db.execute(
                select(OrganizationMembership.organization_id)
                .join(Organization, Organization.id == OrganizationMembership.organization_id)
                .where(OrganizationMembership.user_id == removed_user_id)
                .where(OrganizationMembership.is_active.is_(True))
                .where(Organization.status == "active")
                .order_by(OrganizationMembership.joined_at.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        target_user.default_organization_id = fallback_org_id

    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="organization.member_removed",
        resource_type="organization_membership",
        resource_id=str(removed_membership_id),
        changes={
            "user_id": str(removed_user_id),
            "email": removed_email,
            "role": removed_role,
        },
        organization_id=organization_id,
    )
    await db.commit()
    return removed_user_id


async def create_organization_invitation(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    payload: OrganizationInvitationCreateRequest,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> OrganizationInvitationCreateResponse:
    """Create a cryptographic expiring single-use team invitation scoped to `organization_id`."""
    settings = get_settings()
    if settings.is_production and not settings.email_configured:
        raise ServiceUnavailableError("Email provider is not configured on this server")

    clean_email = payload.email.strip().lower()
    clean_role = _as_org_role(payload.role)
    now = datetime.now(UTC)

    await _acquire_pg_lock(db, f"org_invite:{organization_id}:{clean_email}")

    org = (
        await db.execute(select(Organization).where(Organization.id == organization_id))
    ).scalar_one_or_none()
    if org is None or org.status != "active":
        raise ForbiddenError("Organization workspace is inactive or suspended")

    actor = (await db.execute(select(User).where(User.id == actor_user_id))).scalar_one_or_none()
    inviter_name = actor.full_name if actor else "Organization Administrator"
    inviter_email = actor.email if actor else None

    existing_member = (
        await db.execute(
            select(OrganizationMembership)
            .join(User, User.id == OrganizationMembership.user_id)
            .where(OrganizationMembership.organization_id == organization_id)
            .where(User.email == clean_email)
        )
    ).scalar_one_or_none()
    if existing_member is not None and existing_member.is_active:
        raise ConflictError("User is already an active member of this organization")

    # Mark stale expired pending invites so a clean replacement can be issued
    await db.execute(
        update(OrganizationInvitation)
        .where(OrganizationInvitation.organization_id == organization_id)
        .where(func.lower(OrganizationInvitation.email) == clean_email)
        .where(OrganizationInvitation.status == "pending")
        .where(OrganizationInvitation.expires_at <= now)
        .values(status="expired")
    )

    active_pending = (
        await db.execute(
            select(OrganizationInvitation.id)
            .where(OrganizationInvitation.organization_id == organization_id)
            .where(func.lower(OrganizationInvitation.email) == clean_email)
            .where(OrganizationInvitation.status == "pending")
            .where(OrganizationInvitation.expires_at > now)
        )
    ).scalar_one_or_none()
    if active_pending is not None:
        raise ConflictError("An active invitation is already pending for this email")

    raw_token = generate_opaque_token(32)
    invite = OrganizationInvitation(
        organization_id=organization_id,
        email=clean_email,
        role=clean_role,
        status="pending",
        invited_by=actor_user_id,
        token_hash=hash_token(raw_token),
        expires_at=now + timedelta(minutes=settings.INVITATION_EXPIRE_MINUTES),
    )
    db.add(invite)
    await db.flush()

    await record_audit_log(
        db,
        actor_user_id=actor_user_id,
        actor_ip=actor_ip,
        action="organization.invitation_created",
        resource_type="organization_invitation",
        resource_id=str(invite.id),
        changes={"email": clean_email, "role": clean_role},
        organization_id=organization_id,
    )
    await db.commit()
    await db.refresh(invite)

    delivery = await send_member_invitation_email(
        recipient=clean_email,
        organization_name=org.name,
        inviter_name=inviter_name,
        role=clean_role,
        invitation_token=raw_token,
    )
    serialized = _serialize_invitation(invite, invited_by_email=inviter_email)
    if delivery.sent:
        return OrganizationInvitationCreateResponse(
            invitation=serialized,
            email_sent=True,
            delivery_mode="smtp",
            message=f"Invitation email dispatched to {clean_email}.",
            dev_invitation_token=None,
            invite_path=None,
        )

    dev_tok = raw_token if not settings.is_production else None
    dev_path = f"/accept-invite?token={raw_token}" if dev_tok else None
    mode: Literal["manual_dev_preview", "not_configured"] = (
        "manual_dev_preview" if dev_tok else "not_configured"
    )
    return OrganizationInvitationCreateResponse(
        invitation=serialized,
        email_sent=False,
        delivery_mode=mode,
        message=(
            "No SMTP email provider is configured on this server; no invitation email was sent. "
            "Share the one-time invitation token or link below manually in development mode."
            if dev_tok
            else delivery.message
        ),
        dev_invitation_token=dev_tok,
        invite_path=dev_path,
    )


async def list_organization_invitations(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
) -> list[OrganizationInvitationOut]:
    """List invitations scoped strictly to `organization_id` without ever returning secrets."""
    now = datetime.now(UTC)
    inviter = User
    rows = (
        await db.execute(
            select(OrganizationInvitation, inviter.email)
            .outerjoin(inviter, inviter.id == OrganizationInvitation.invited_by)
            .where(OrganizationInvitation.organization_id == organization_id)
            .order_by(OrganizationInvitation.created_at.desc())
        )
    ).all()
    results: list[OrganizationInvitationOut] = []
    for inv, inviter_email in rows:
        eff_status = "expired" if inv.status == "pending" and inv.expires_at <= now else inv.status
        results.append(
            _serialize_invitation(
                inv,
                invited_by_email=inviter_email,
                effective_status=eff_status,
            )
        )
    return results


async def revoke_organization_invitation(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    invitation_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_ip: str | None,
) -> None:
    """Revoke a pending organization invitation cleanly."""
    invite = (
        await db.execute(
            select(OrganizationInvitation)
            .where(OrganizationInvitation.id == invitation_id)
            .where(OrganizationInvitation.organization_id == organization_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if invite is None:
        raise NotFoundError("Invitation not found in organization")
    if invite.status == "accepted":
        raise ConflictError("Accepted invitations cannot be revoked")
    if invite.status != "revoked":
        invite.status = "revoked"
        invite.revoked_at = datetime.now(UTC)
        await record_audit_log(
            db,
            actor_user_id=actor_user_id,
            actor_ip=actor_ip,
            action="organization.invitation_revoked",
            resource_type="organization_invitation",
            resource_id=str(invite.id),
            changes={"email": invite.email, "role": invite.role},
            organization_id=organization_id,
        )
        await db.commit()


async def preview_organization_invitation(
    db: AsyncSession,
    *,
    raw_token: str,
) -> InvitationPreviewResponse:
    """Validate an invitation token and inspect whether the invitee already holds an account."""
    now = datetime.now(UTC)
    digest = hash_token(raw_token.strip())
    inv = (
        await db.execute(
            select(OrganizationInvitation)
            .options(joinedload(OrganizationInvitation.organization))
            .where(OrganizationInvitation.token_hash == digest)
        )
    ).scalar_one_or_none()
    if inv is None or inv.status != "pending":
        raise UnauthorizedError("Invalid, revoked, or already used invitation token")
    if inv.expires_at <= now:
        inv.status = "expired"
        await db.commit()
        raise UnauthorizedError("Invitation token has expired")
    if inv.organization is None or inv.organization.status != "active":
        raise ForbiddenError("Organization workspace is suspended or inactive")

    existing_user = (
        await db.execute(select(User.id).where(User.email == inv.email))
    ).scalar_one_or_none()
    return InvitationPreviewResponse(
        valid=True,
        email=inv.email,
        role=_as_org_role(inv.role),
        organization_id=inv.organization_id,
        organization_name=inv.organization.name,
        organization_slug=inv.organization.slug,
        expires_at=inv.expires_at,
        existing_user_exists=existing_user is not None,
    )


async def accept_organization_invitation(
    db: AsyncSession,
    *,
    raw_token: str,
    full_name: str | None,
    password: str | None,
    authenticated_user: User | None,
    actor_ip: str | None,
) -> InvitationAcceptResponse:
    """Atomically accept a single-use invitation, linking existing user or registering new user."""
    now = datetime.now(UTC)
    digest = hash_token(raw_token.strip())

    inv = (
        await db.execute(
            select(OrganizationInvitation)
            .options(selectinload(OrganizationInvitation.organization))
            .where(OrganizationInvitation.token_hash == digest)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if inv is None or inv.status != "pending":
        raise UnauthorizedError("Invalid, revoked, or already used invitation token")
    if inv.expires_at <= now:
        inv.status = "expired"
        await db.commit()
        raise UnauthorizedError("Invitation token has expired")
    if inv.organization is None or inv.organization.status != "active":
        raise ForbiddenError("Organization workspace is suspended or inactive")

    org = inv.organization
    await _acquire_pg_lock(db, f"org_accept_email:{inv.email}")

    existing_user = (
        await db.execute(select(User).where(User.email == inv.email).with_for_update())
    ).scalar_one_or_none()

    linked_existing = existing_user is not None
    if existing_user is not None:
        if not existing_user.is_active:
            raise ForbiddenError("User account is disabled")

        # Anti-hijack safeguard: require active matching session OR existing password verification
        if authenticated_user is not None:
            if authenticated_user.email.strip().lower() != inv.email:
                raise ForbiddenError("Signed-in account email does not match this invitation")
        else:
            if not password or not verify_password(password, existing_user.password_hash):
                raise UnauthorizedError(
                    "Existing account password or active matching sign-in is required to "
                    "accept this invitation"
                )

        membership = (
            await db.execute(
                select(OrganizationMembership)
                .where(OrganizationMembership.organization_id == inv.organization_id)
                .where(OrganizationMembership.user_id == existing_user.id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if membership is not None and membership.is_active:
            raise ConflictError("User is already an active member of this organization")

        if membership is None:
            membership = OrganizationMembership(
                organization_id=inv.organization_id,
                user_id=existing_user.id,
                role=_as_org_role(inv.role),
                is_active=True,
                invited_by=inv.invited_by,
                joined_at=now,
            )
            db.add(membership)
        else:
            membership.role = _as_org_role(inv.role)
            membership.is_active = True
            membership.invited_by = inv.invited_by
            membership.joined_at = now

        if existing_user.default_organization_id is None:
            existing_user.default_organization_id = inv.organization_id

        actor = existing_user
    else:
        if authenticated_user is not None:
            raise ForbiddenError(
                "Signed-in user cannot accept an invitation for a different unregistered email"
            )
        clean_name = (full_name or "").strip()
        if len(clean_name) < 2:
            raise ValidationFailedError("Full name (at least 2 characters) is required")
        try:
            validated_pw = validate_password_strength(password or "")
        except ValueError as exc:
            raise ValidationFailedError(str(exc)) from exc

        tz = str((org.profile or {}).get("timezone") or "UTC")
        actor = User(
            email=inv.email,
            full_name=clean_name,
            password_hash=hash_password(validated_pw),
            role=to_legacy_user_role(inv.role),
            default_organization_id=inv.organization_id,
            timezone=tz,
            is_active=True,
        )
        db.add(actor)
        await db.flush()

        membership = OrganizationMembership(
            organization_id=inv.organization_id,
            user_id=actor.id,
            role=_as_org_role(inv.role),
            is_active=True,
            invited_by=inv.invited_by,
            joined_at=now,
        )
        db.add(membership)

    await db.flush()
    inv.status = "accepted"
    inv.accepted_at = now
    inv.accepted_by = actor.id

    await record_audit_log(
        db,
        actor_user_id=actor.id,
        actor_ip=actor_ip,
        action="organization.invitation_accepted",
        resource_type="organization_membership",
        resource_id=str(membership.id),
        changes={
            "email": inv.email,
            "role": inv.role,
            "linked_existing_user": linked_existing,
            "invitation_id": str(inv.id),
        },
        organization_id=inv.organization_id,
    )
    await db.commit()

    return InvitationAcceptResponse(
        accepted=True,
        linked_existing_user=linked_existing,
        message=f"Joined workspace '{org.name}' as {inv.role}. Sign in to continue.",
        user_id=actor.id,
        email=actor.email,
        full_name=actor.full_name,
        role=_as_org_role(inv.role),
        organization_id=org.id,
        organization_name=org.name,
        organization_slug=org.slug,
    )


async def list_user_organizations(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
) -> list[OrganizationSummaryOut]:
    """Return active organization workspaces where `user_id` holds an active membership."""
    rows = (
        await db.execute(
            select(OrganizationMembership)
            .options(joinedload(OrganizationMembership.organization))
            .join(Organization, Organization.id == OrganizationMembership.organization_id)
            .where(OrganizationMembership.user_id == user_id)
            .where(OrganizationMembership.is_active.is_(True))
            .where(Organization.status == "active")
            .order_by(Organization.name.asc())
        )
    ).scalars().all()
    return [
        serialize_org_summary(m.organization, role=m.role)
        for m in rows
        if m.organization is not None
    ]


async def switch_user_organization(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    target_organization_id: uuid.UUID,
    device_info: str | None,
    ip_address: str | None,
    previous_refresh_token: str | None = None,
) -> tuple[User, str, str, OrganizationSummaryOut]:
    """Switch active workspace after verifying active membership and issue org-bound tokens."""
    settings = get_settings()
    now = datetime.now(UTC)

    user = (
        await db.execute(
            select(User)
            .options(selectinload(User.memberships).joinedload(OrganizationMembership.organization))
            .where(User.id == user_id)
        )
    ).scalar_one_or_none()
    if user is None or not user.is_active:
        raise UnauthorizedError("User account inactive or unavailable")

    target_membership: OrganizationMembership | None = None
    for m in user.memberships or []:
        if (
            m.organization_id == target_organization_id
            and m.is_active
            and m.organization is not None
            and m.organization.status == "active"
        ):
            target_membership = m
            break

    if target_membership is None or target_membership.organization is None:
        raise ForbiddenError("Organization membership is inactive, suspended, or unauthorized")

    if previous_refresh_token:
        prev_digest = hash_token(previous_refresh_token)
        prev_row = (
            await db.execute(select(RefreshToken).where(RefreshToken.token_hash == prev_digest))
        ).scalar_one_or_none()
        if prev_row is not None:
            await db.execute(
                update(RefreshToken)
                .where(RefreshToken.token_family_id == prev_row.token_family_id)
                .where(RefreshToken.revoked_at.is_(None))
                .values(revoked_at=now)
            )

    user.default_organization_id = target_organization_id
    raw_refresh = generate_opaque_token(32)
    db.add(
        RefreshToken(
            organization_id=target_organization_id,
            user_id=user.id,
            token_family_id=uuid.uuid4(),
            token_hash=hash_token(raw_refresh),
            device_info=device_info,
            ip_address=ip_address,
            expires_at=now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
            created_at=now,
        )
    )

    org_summary = serialize_org_summary(target_membership.organization, role=target_membership.role)
    await record_audit_log(
        db,
        actor_user_id=user.id,
        actor_ip=ip_address,
        action="auth.organization_switched",
        resource_type="organization",
        resource_id=str(target_organization_id),
        changes={"slug": org_summary.slug, "role": target_membership.role},
        organization_id=target_organization_id,
    )
    user_id_str = str(user.id)
    user_email = user.email
    effective_legacy_role = to_legacy_user_role(target_membership.role)
    org_role = target_membership.role
    await db.commit()
    await db.refresh(user)

    access_token = create_access_token(
        subject=user_id_str,
        role=effective_legacy_role,
        email=user_email,
        org_id=str(target_organization_id),
        org_role=org_role,
    )
    return user, access_token, raw_refresh, org_summary
