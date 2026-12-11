import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  Copy,
  FileCheck2,
  KeyRound,
  Lock,
  MailPlus,
  Shield,
  Trash2,
  UserCheck,
  UserPlus,
  Users,
} from "lucide-react";

import {
  changeOwnPasswordRequest,
  createUser,
  fetchAuditLogs,
  fetchUsers,
  updateUser,
} from "../../api/auth";
import {
  createOrganizationInvitation,
  fetchOrganizationInvitations,
  fetchOrganizationMembers,
  removeOrganizationMember,
  revokeOrganizationInvitation,
  updateOrganizationMember,
} from "../../api/organizations";
import { canOperateIntegrations, isOrgAdminUser, useAuthStore } from "../../stores/authStore";
import type {
  OrganizationInvitationCreateResponse,
  OrganizationRole,
  UserRole,
} from "../../types/api";
import { formatRelativeTime } from "../../utils/format";

export function UsersAccessPage() {
  const queryClient = useQueryClient();
  const currentUser = useAuthStore((s) => s.user);
  const organization = useAuthStore((s) => s.organization) ?? currentUser?.organization ?? null;

  const isAdmin = isOrgAdminUser(currentUser, organization);
  const canViewDirectory = canOperateIntegrations(currentUser, organization);
  const orgRole =
    organization?.my_role ??
    (currentUser?.role === "admin"
      ? "org_admin"
      : currentUser?.role === "responder"
        ? "engineer"
        : "viewer");

  // Direct account provisioning (legacy /users endpoint preserved)
  const [newEmail, setNewEmail] = useState("");
  const [newName, setNewName] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [newRole, setNewRole] = useState<UserRole>("responder");

  // Organization invitation state (Phase D)
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState<OrganizationRole>("engineer");
  const [lastInviteResult, setLastInviteResult] =
    useState<OrganizationInvitationCreateResponse | null>(null);
  const [copiedInvite, setCopiedInvite] = useState(false);

  // Two-step membership removal confirmation state
  const [confirmRemoveId, setConfirmRemoveId] = useState<string | null>(null);

  // Self-service password change state
  const [currentPassword, setCurrentPassword] = useState("");
  const [nextPassword, setNextPassword] = useState("");

  // Admin password reset target
  const [resetTargetId, setResetTargetId] = useState<string | null>(null);
  const [resetPasswordVal, setResetPasswordVal] = useState("");

  const { data: rawMembers = [], isLoading: membersLoading } = useQuery({
    queryKey: ["org-members", organization?.id],
    queryFn: fetchOrganizationMembers,
    enabled: canViewDirectory,
  });
  const orgMembers = Array.isArray(rawMembers) ? rawMembers : [];

  const { data: rawInvitations = [], isLoading: invitationsLoading } = useQuery({
    queryKey: ["org-invitations", organization?.id],
    queryFn: fetchOrganizationInvitations,
    enabled: isAdmin,
  });
  const invitations = Array.isArray(rawInvitations) ? rawInvitations : [];

  const { data: rawUsers = [], isLoading } = useQuery({
    queryKey: ["users", organization?.id],
    queryFn: fetchUsers,
    enabled: canViewDirectory,
  });
  const users = Array.isArray(rawUsers) ? rawUsers : [];

  const { data: auditPage } = useQuery({
    queryKey: ["audit-logs", organization?.id],
    queryFn: () => fetchAuditLogs(25, 0),
    enabled: isAdmin,
  });

  const invalidateAllTeamQueries = () => {
    void queryClient.invalidateQueries({ queryKey: ["org-members"] });
    void queryClient.invalidateQueries({ queryKey: ["org-invitations"] });
    void queryClient.invalidateQueries({ queryKey: ["users"] });
    void queryClient.invalidateQueries({ queryKey: ["audit-logs"] });
  };

  const inviteMut = useMutation({
    mutationFn: createOrganizationInvitation,
    onSuccess: (res) => {
      setInviteEmail("");
      setLastInviteResult(res);
      setCopiedInvite(false);
      invalidateAllTeamQueries();
    },
  });

  const revokeInviteMut = useMutation({
    mutationFn: revokeOrganizationInvitation,
    onSuccess: invalidateAllTeamQueries,
  });

  const updateMemberMut = useMutation({
    mutationFn: ({
      membershipId,
      role,
      is_active,
    }: {
      membershipId: string;
      role?: OrganizationRole;
      is_active?: boolean;
    }) => updateOrganizationMember(membershipId, { role, is_active }),
    onSuccess: invalidateAllTeamQueries,
  });

  const removeMemberMut = useMutation({
    mutationFn: removeOrganizationMember,
    onSuccess: () => {
      setConfirmRemoveId(null);
      invalidateAllTeamQueries();
    },
  });

  const createUserMut = useMutation({
    mutationFn: createUser,
    onSuccess: () => {
      setNewEmail("");
      setNewName("");
      setNewPassword("");
      invalidateAllTeamQueries();
    },
  });

  const updateMut = useMutation({
    mutationFn: ({
      id,
      role,
      is_active,
      password,
    }: {
      id: string;
      role?: UserRole;
      is_active?: boolean;
      password?: string;
    }) => updateUser(id, { role, is_active, password }),
    onSuccess: () => {
      setResetTargetId(null);
      setResetPasswordVal("");
      invalidateAllTeamQueries();
    },
  });

  const changePwdMut = useMutation({
    mutationFn: changeOwnPasswordRequest,
    onSuccess: () => {
      setCurrentPassword("");
      setNextPassword("");
      void queryClient.invalidateQueries({ queryKey: ["audit-logs"] });
    },
  });

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold text-white">Team, User &amp; Access Management</h1>
        <p className="text-xs text-slate-400">
          Organization-scoped team invitations, RBAC role assignments (<code>org_admin</code>,{" "}
          <code>engineer</code>, <code>viewer</code>), membership lifecycle, and security audit trail.
        </p>
      </div>

      {/* Current Session Summary + Role Matrix */}
      <section className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <UserCheck className="h-5 w-5 text-cyan-400" />
            <div>
              <div className="text-sm font-semibold text-white">
                {currentUser?.full_name} ({currentUser?.email})
              </div>
              <div className="text-slate-400">
                Active Role:{" "}
                <span className="font-mono uppercase text-cyan-300">{orgRole}</span>{" "}
                {organization ? `• Workspace: ${organization.name} ` : ""}• JWT in-memory +
                rotating HttpOnly refresh cookie
              </div>
            </div>
          </div>
          <div className="flex flex-wrap gap-2 text-[11px]">
            <span className="rounded bg-slate-950 px-2.5 py-1 text-slate-300 ring-1 ring-slate-800">
              org_admin: company settings, invite/remove members, credentials, audit logs
            </span>
            <span className="rounded bg-slate-950 px-2.5 py-1 text-slate-300 ring-1 ring-slate-800">
              engineer: view team, acknowledge, investigate, resolve, silences, simulate
            </span>
            <span className="rounded bg-slate-950 px-2.5 py-1 text-slate-300 ring-1 ring-slate-800">
              viewer: read-only authorized dashboards &amp; incidents
            </span>
          </div>
        </div>

        {/* Self-Service Password Rotation */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            changePwdMut.mutate({
              current_password: currentPassword,
              new_password: nextPassword,
            });
          }}
          className="grid grid-cols-1 gap-2 border-t border-slate-800 pt-4 sm:grid-cols-4"
        >
          <div className="flex items-center gap-1.5 font-semibold text-slate-200 sm:col-span-1">
            <Lock className="h-3.5 w-3.5 text-cyan-400" /> Change Your Password
          </div>
          <input
            type="password"
            required
            value={currentPassword}
            onChange={(e) => setCurrentPassword(e.target.value)}
            placeholder="Current password"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-white"
          />
          <input
            type="password"
            required
            minLength={10}
            value={nextPassword}
            onChange={(e) => setNextPassword(e.target.value)}
            placeholder="New strong password (min 10 chars)"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-white"
          />
          <button
            type="submit"
            disabled={changePwdMut.isPending}
            className="rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 font-semibold text-cyan-200 hover:bg-cyan-500/25 disabled:opacity-50"
          >
            {changePwdMut.isPending ? "Updating..." : "Update Password"}
          </button>
          {changePwdMut.isError ? (
            <div className="text-rose-300 sm:col-span-4">{changePwdMut.error.message}</div>
          ) : null}
          {changePwdMut.isSuccess ? (
            <div className="text-emerald-300 sm:col-span-4">
              Password updated with Argon2id and prior refresh sessions revoked.
            </div>
          ) : null}
        </form>
      </section>

      {/* Organization Team Invitations (org_admin only) */}
      {isAdmin ? (
        <section
          data-testid="org-invitations-section"
          className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm font-semibold text-white">
              <MailPlus className="h-4 w-4 text-cyan-400" />
              Invite Team Members ({invitations.length})
            </div>
            <span className="text-[11px] text-slate-400">
              Single-use expiring tokens; supports new employees or linking existing users
            </span>
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              inviteMut.mutate({ email: inviteEmail.trim(), role: inviteRole });
            }}
            className="grid grid-cols-1 gap-2 sm:grid-cols-12"
          >
            <input
              type="email"
              required
              aria-label="Invite employee email"
              value={inviteEmail}
              onChange={(e) => setInviteEmail(e.target.value)}
              placeholder="Invite employee email (e.g. sre@company.com)"
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white sm:col-span-6"
            />
            <select
              aria-label="Invitation role"
              value={inviteRole}
              onChange={(e) => setInviteRole(e.target.value as OrganizationRole)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-white sm:col-span-3"
            >
              <option value="engineer">engineer (Incident Responder)</option>
              <option value="viewer">viewer (Read-Only)</option>
              <option value="org_admin">org_admin (Organization Admin)</option>
            </select>
            <button
              type="submit"
              disabled={inviteMut.isPending}
              className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-cyan-600 px-3 py-2 font-semibold text-white hover:bg-cyan-500 disabled:opacity-50 sm:col-span-3"
            >
              <MailPlus className="h-3.5 w-3.5" />
              {inviteMut.isPending ? "Creating Invite..." : "Send Invitation"}
            </button>
          </form>

          {inviteMut.isError ? (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-2.5 text-rose-200">
              {inviteMut.error.message}
            </div>
          ) : null}

          {lastInviteResult ? (
            <div
              data-testid="invitation-created-preview"
              className={`space-y-2 rounded-xl border p-3.5 ${
                lastInviteResult.email_sent
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-100"
                  : "border-amber-500/40 bg-amber-500/10 text-amber-100"
              }`}
            >
              <div className="flex items-center gap-2 font-semibold">
                {lastInviteResult.email_sent ? (
                  <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                ) : (
                  <AlertTriangle className="h-4 w-4 text-amber-400" />
                )}
                <span>{lastInviteResult.message}</span>
              </div>
              {lastInviteResult.dev_invitation_token ? (
                <div className="space-y-2 rounded-lg border border-slate-700 bg-slate-950 p-2.5 text-slate-200">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-mono text-[11px] text-cyan-300">
                      Invite Path: {lastInviteResult.invite_path}
                    </span>
                    <button
                      type="button"
                      onClick={() => {
                        if (navigator.clipboard && lastInviteResult.dev_invitation_token) {
                          const url = `${window.location.origin}/accept-invite?token=${lastInviteResult.dev_invitation_token}`;
                          void navigator.clipboard.writeText(url);
                          setCopiedInvite(true);
                        }
                      }}
                      className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-1 text-[11px] hover:bg-slate-800"
                    >
                      <Copy className="h-3 w-3" />
                      {copiedInvite ? "Copied Link" : "Copy Invite Link"}
                    </button>
                  </div>
                  <code className="block break-all font-mono text-[11px] text-slate-400">
                    Token: {lastInviteResult.dev_invitation_token}
                  </code>
                </div>
              ) : null}
            </div>
          ) : null}

          {invitationsLoading ? (
            <div className="text-slate-400">Loading invitations...</div>
          ) : invitations.length > 0 ? (
            <div className="space-y-2">
              {invitations.map((inv) => (
                <div
                  key={inv.id}
                  data-testid={`invitation-row-${inv.email}`}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950 p-3"
                >
                  <div>
                    <div className="font-semibold text-white">{inv.email}</div>
                    <div className="text-[11px] text-slate-400">
                      Role: <span className="font-mono text-cyan-300">{inv.role}</span> • Status:{" "}
                      <span className="uppercase">{inv.status}</span> • Expires{" "}
                      {formatRelativeTime(inv.expires_at)}
                    </div>
                  </div>
                  {inv.status === "pending" ? (
                    <button
                      type="button"
                      disabled={revokeInviteMut.isPending}
                      onClick={() => revokeInviteMut.mutate(inv.id)}
                      className="rounded border border-rose-500/40 bg-rose-500/10 px-2.5 py-1 text-[11px] font-medium text-rose-200 hover:bg-rose-500/20"
                    >
                      Revoke Invitation
                    </button>
                  ) : null}
                </div>
              ))}
            </div>
          ) : (
            <div className="rounded-lg border border-dashed border-slate-800 bg-slate-950/50 p-3 text-slate-500">
              No pending or historical invitations for this organization yet.
            </div>
          )}
        </section>
      ) : null}

      {/* Organization Memberships (Phase D primary member & role lifecycle) */}
      {canViewDirectory && orgMembers.length > 0 ? (
        <section
          data-testid="org-members-section"
          className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs"
        >
          <div className="flex items-center gap-2 text-sm font-semibold text-white">
            <Users className="h-4 w-4 text-cyan-400" />
            Organization Members ({orgMembers.length})
          </div>

          {updateMemberMut.isError ? (
            <div
              data-testid="member-mutation-error"
              className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-2.5 text-rose-200"
            >
              {updateMemberMut.error.message}
            </div>
          ) : null}
          {removeMemberMut.isError ? (
            <div
              data-testid="member-removal-error"
              className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-2.5 text-rose-200"
            >
              {removeMemberMut.error.message}
            </div>
          ) : null}

          {membersLoading ? (
            <div className="text-slate-400">Loading organization members...</div>
          ) : (
            <div className="space-y-2">
              {orgMembers.map((m) => {
                const isSelf = m.user_id === currentUser?.id;
                const confirming = confirmRemoveId === m.id;
                return (
                  <div
                    key={m.id}
                    data-testid={`org-member-row-${m.email}`}
                    className="space-y-2 rounded-lg border border-slate-800 bg-slate-950 p-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <div className="font-semibold text-white">
                          {m.full_name}{" "}
                          {isSelf ? (
                            <span className="ml-1 rounded bg-cyan-500/15 px-1.5 py-0.5 text-[10px] text-cyan-300">
                              YOU
                            </span>
                          ) : null}
                          {!m.is_active ? (
                            <span className="ml-1 rounded bg-rose-500/20 px-1.5 py-0.5 text-[10px] text-rose-300">
                              INACTIVE
                            </span>
                          ) : null}
                        </div>
                        <div className="text-slate-400">{m.email}</div>
                      </div>

                      {isAdmin ? (
                        <div className="flex flex-wrap items-center gap-2">
                          <select
                            aria-label={`Organization role for ${m.email}`}
                            value={m.role}
                            onChange={(e) =>
                              updateMemberMut.mutate({
                                membershipId: m.id,
                                role: e.target.value as OrganizationRole,
                              })
                            }
                            className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-white"
                          >
                            <option value="org_admin">org_admin</option>
                            <option value="engineer">engineer</option>
                            <option value="viewer">viewer</option>
                          </select>

                          <button
                            type="button"
                            disabled={isSelf && m.is_active}
                            onClick={() =>
                              updateMemberMut.mutate({
                                membershipId: m.id,
                                is_active: !m.is_active,
                              })
                            }
                            className="rounded border border-slate-700 px-2 py-1 text-slate-300 hover:bg-slate-800 disabled:opacity-40"
                          >
                            {m.is_active ? "Suspend Member" : "Reactivate"}
                          </button>

                          {!confirming ? (
                            <button
                              type="button"
                              aria-label={`Remove ${m.email}`}
                              onClick={() => setConfirmRemoveId(m.id)}
                              className="inline-flex items-center gap-1 rounded border border-rose-500/40 bg-rose-500/10 px-2 py-1 text-rose-200 hover:bg-rose-500/20"
                            >
                              <Trash2 className="h-3 w-3" />
                              Remove
                            </button>
                          ) : null}
                        </div>
                      ) : (
                        <span className="rounded bg-slate-800 px-2 py-0.5 font-mono uppercase text-cyan-300">
                          {m.role}
                        </span>
                      )}
                    </div>

                    {isAdmin && confirming ? (
                      <div
                        data-testid={`confirm-remove-bar-${m.email}`}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-rose-100"
                      >
                        <span>
                          Remove <strong>{m.email}</strong> from this organization? Active sessions
                          in this workspace will be revoked immediately.
                        </span>
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            disabled={removeMemberMut.isPending}
                            onClick={() => removeMemberMut.mutate(m.id)}
                            className="rounded bg-rose-600 px-2.5 py-1 font-semibold text-white hover:bg-rose-500"
                          >
                            Confirm Remove
                          </button>
                          <button
                            type="button"
                            onClick={() => setConfirmRemoveId(null)}
                            className="rounded border border-slate-600 px-2.5 py-1 text-slate-200 hover:bg-slate-800"
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    ) : null}
                  </div>
                );
              })}
            </div>
          )}
        </section>
      ) : null}

      <div className="grid grid-cols-1 gap-6 xl:grid-cols-12">
        <section className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs xl:col-span-7">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm font-semibold text-white">
              <Shield className="h-4 w-4 text-cyan-400" />
              Team Directory ({users.length})
              <span className="rounded bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber-200">
                Legacy Directory
              </span>
            </div>
          </div>
          <p className="text-[11px] text-slate-400">
            Legacy <code className="text-cyan-300">/users</code> compatibility provisioning table.
            Use the Organization Members &amp; Invitations panels above for invitation workflows and
            tenant role management.
          </p>

          {!canViewDirectory ? (
            <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 text-slate-400">
              Company user directory and provisioning are restricted to{" "}
              <code className="text-cyan-300">admin</code> and{" "}
              <code className="text-cyan-300">responder</code> roles.
            </div>
          ) : (
            <>
              {isAdmin ? (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    createUserMut.mutate({
                      email: newEmail,
                      full_name: newName,
                      password: newPassword,
                      role: newRole,
                    });
                  }}
                  className="grid grid-cols-1 gap-2 sm:grid-cols-2"
                >
                  <input
                    type="email"
                    required
                    value={newEmail}
                    onChange={(e) => setNewEmail(e.target.value)}
                    placeholder="Work email"
                    className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                  />
                  <input
                    required
                    value={newName}
                    onChange={(e) => setNewName(e.target.value)}
                    placeholder="Full Name"
                    className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                  />
                  <input
                    type="password"
                    required
                    minLength={10}
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    placeholder="Strong password (Aa1! + 10 chars)"
                    className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                  />
                  <div className="flex gap-2">
                    <select
                      value={newRole}
                      onChange={(e) => setNewRole(e.target.value as UserRole)}
                      className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 text-white"
                    >
                      <option value="responder">responder (DevOps Engineer)</option>
                      <option value="viewer">viewer (Read-Only)</option>
                      <option value="admin">admin (Administrator)</option>
                    </select>
                    <button
                      type="submit"
                      disabled={createUserMut.isPending}
                      className="inline-flex items-center gap-1 rounded-lg bg-cyan-600 px-3 py-2 font-semibold text-white hover:bg-cyan-500"
                    >
                      <UserPlus className="h-3.5 w-3.5" />
                      Create
                    </button>
                  </div>
                  {createUserMut.isError ? (
                    <div className="text-rose-300 sm:col-span-2">
                      {createUserMut.error.message}
                    </div>
                  ) : null}
                </form>
              ) : null}

              {updateMut.isError ? (
                <div className="rounded border border-rose-500/40 bg-rose-500/10 p-2.5 text-rose-200">
                  {updateMut.error.message}
                </div>
              ) : null}

              {isLoading ? (
                <div className="text-slate-400">Loading users...</div>
              ) : (
                <div className="space-y-2">
                  {users.map((u) => {
                    const isSelf = u.id === currentUser?.id;
                    return (
                      <div
                        key={u.id}
                        className="space-y-2 rounded-lg border border-slate-800 bg-slate-950 p-3"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div>
                            <div className="font-semibold text-white">
                              {u.full_name}{" "}
                              {!u.is_active ? (
                                <span className="ml-1 rounded bg-rose-500/20 px-1.5 py-0.5 text-[10px] text-rose-300">
                                  DISABLED
                                </span>
                              ) : null}
                            </div>
                            <div className="text-slate-400">{u.email}</div>
                          </div>
                          {isAdmin ? (
                            <div className="flex flex-wrap items-center gap-2">
                              <select
                                aria-label={`Role for ${u.email}`}
                                value={u.role}
                                onChange={(e) =>
                                  updateMut.mutate({ id: u.id, role: e.target.value as UserRole })
                                }
                                className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-white"
                              >
                                <option value="admin">admin</option>
                                <option value="responder">responder</option>
                                <option value="viewer">viewer</option>
                              </select>
                              <button
                                type="button"
                                onClick={() => {
                                  setResetTargetId(resetTargetId === u.id ? null : u.id);
                                  setResetPasswordVal("");
                                }}
                                className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-1 text-slate-300 hover:bg-slate-800"
                              >
                                <KeyRound className="h-3 w-3" /> Reset Password
                              </button>
                              <button
                                type="button"
                                disabled={isSelf && u.is_active}
                                title={
                                  isSelf && u.is_active
                                    ? "Administrators cannot deactivate their own account"
                                    : undefined
                                }
                                onClick={() =>
                                  updateMut.mutate({ id: u.id, is_active: !u.is_active })
                                }
                                className="rounded border border-slate-700 px-2 py-1 text-slate-300 hover:bg-slate-800 disabled:opacity-40"
                              >
                                {u.is_active ? "Disable" : "Enable"}
                              </button>
                            </div>
                          ) : (
                            <span className="rounded bg-slate-800 px-2 py-0.5 font-mono uppercase text-cyan-300">
                              {u.role}
                            </span>
                          )}
                        </div>

                        {isAdmin && resetTargetId === u.id ? (
                          <form
                            onSubmit={(e) => {
                              e.preventDefault();
                              updateMut.mutate({ id: u.id, password: resetPasswordVal });
                            }}
                            className="flex flex-wrap items-center gap-2 border-t border-slate-800 pt-2"
                          >
                            <input
                              type="password"
                              required
                              minLength={10}
                              value={resetPasswordVal}
                              onChange={(e) => setResetPasswordVal(e.target.value)}
                              placeholder="New temporary strong password"
                              className="min-w-[200px] flex-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-white"
                            />
                            <button
                              type="submit"
                              disabled={updateMut.isPending}
                              className="rounded bg-cyan-600 px-2.5 py-1 font-semibold text-white hover:bg-cyan-500"
                            >
                              Save Password
                            </button>
                          </form>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          )}
        </section>

        {/* Security Audit Log */}
        <section className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs xl:col-span-5">
          <div className="flex items-center gap-2 text-sm font-semibold text-white">
            <FileCheck2 className="h-4 w-4 text-cyan-400" />
            Security Audit Logs
          </div>

          {!isAdmin ? (
            <div className="rounded-lg bg-slate-950 p-4 text-slate-400">
              Audit logs are visible only to <code className="text-cyan-300">admin</code> users.
            </div>
          ) : (
            <div className="max-h-96 space-y-2 overflow-y-auto">
              {(auditPage?.items ?? []).map((log) => (
                <div key={log.id} className="rounded-lg border border-slate-800 bg-slate-950 p-2.5">
                  <div className="flex justify-between">
                    <span className="font-mono font-semibold text-cyan-300">{log.action}</span>
                    <span className="text-slate-500">{formatRelativeTime(log.created_at)}</span>
                  </div>
                  <div className="mt-1 text-slate-400">
                    {log.resource_type} {log.resource_id ? `(${log.resource_id.slice(0, 8)}…)` : ""}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
