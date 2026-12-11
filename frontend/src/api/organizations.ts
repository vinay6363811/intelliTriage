import { apiFetch } from "./client";
import type {
  OnboardingCompletePayload,
  OnboardingCompleteResponse,
  OrganizationDetail,
  OrganizationInvitation,
  OrganizationInvitationCreateResponse,
  OrganizationMember,
  OrganizationRole,
} from "../types/api";

export function fetchCurrentOrganization(): Promise<OrganizationDetail> {
  return apiFetch<OrganizationDetail>("/organizations/current");
}

export function updateOrganizationProfile(payload: {
  name?: string;
  industry?: string | null;
  company_size?: string | null;
  primary_region?: string | null;
  timezone?: string;
  support_email?: string | null;
  website?: string | null;
}): Promise<OrganizationDetail> {
  return apiFetch<OrganizationDetail>("/organizations/current/profile", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function updateOrganizationSettings(payload: {
  correlation_window_seconds?: number;
  auto_resolve_grace_seconds?: number;
  alert_retention_days?: number;
  slack_notifications_enabled?: boolean;
  webpush_enabled?: boolean;
}): Promise<OrganizationDetail> {
  return apiFetch<OrganizationDetail>("/organizations/current/settings", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function completeCompanyOnboarding(
  payload: OnboardingCompletePayload,
): Promise<OnboardingCompleteResponse> {
  return apiFetch<OnboardingCompleteResponse>("/organizations/current/onboarding/complete", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function skipCompanyOnboarding(): Promise<OrganizationDetail> {
  return apiFetch<OrganizationDetail>("/organizations/current/onboarding/skip", {
    method: "POST",
  });
}

export async function fetchOrganizationMembers(): Promise<OrganizationMember[]> {
  const raw = await apiFetch<unknown>("/organizations/current/members");
  return Array.isArray(raw) ? (raw as OrganizationMember[]) : [];
}

export function updateOrganizationMember(
  membershipId: string,
  payload: { role?: OrganizationRole; is_active?: boolean },
): Promise<OrganizationMember> {
  return apiFetch<OrganizationMember>(`/organizations/current/members/${membershipId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function removeOrganizationMember(membershipId: string): Promise<void> {
  return apiFetch<void>(`/organizations/current/members/${membershipId}`, {
    method: "DELETE",
  });
}

export function fetchOrganizationInvitations(): Promise<OrganizationInvitation[]> {
  return apiFetch<OrganizationInvitation[]>("/organizations/current/invitations");
}

export function createOrganizationInvitation(payload: {
  email: string;
  role: OrganizationRole;
}): Promise<OrganizationInvitationCreateResponse> {
  return apiFetch<OrganizationInvitationCreateResponse>("/organizations/current/invitations", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function revokeOrganizationInvitation(invitationId: string): Promise<void> {
  return apiFetch<void>(`/organizations/current/invitations/${invitationId}`, {
    method: "DELETE",
  });
}
