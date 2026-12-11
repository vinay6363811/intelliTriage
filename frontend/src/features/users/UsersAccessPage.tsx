import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileCheck2, KeyRound, Lock, Shield, UserCheck, UserPlus } from "lucide-react";

import {
  changeOwnPasswordRequest,
  createUser,
  fetchAuditLogs,
  fetchUsers,
  updateUser,
} from "../../api/auth";
import { useAuthStore } from "../../stores/authStore";
import type { UserRole } from "../../types/api";
import { formatRelativeTime } from "../../utils/format";

export function UsersAccessPage() {
  const queryClient = useQueryClient();
  const currentUser = useAuthStore((s) => s.user);
  const isAdmin = currentUser?.role === "admin";
  const canViewDirectory = isAdmin || currentUser?.role === "responder";

  const [newEmail, setNewEmail] = useState("");
  const [newName, setNewName] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [newRole, setNewRole] = useState<UserRole>("responder");

  // Self-service password change state
  const [currentPassword, setCurrentPassword] = useState("");
  const [nextPassword, setNextPassword] = useState("");

  // Admin password reset target
  const [resetTargetId, setResetTargetId] = useState<string | null>(null);
  const [resetPasswordVal, setResetPasswordVal] = useState("");

  const { data: users = [], isLoading } = useQuery({
    queryKey: ["users"],
    queryFn: fetchUsers,
    enabled: canViewDirectory,
  });

  const { data: auditPage } = useQuery({
    queryKey: ["audit-logs"],
    queryFn: () => fetchAuditLogs(25, 0),
    enabled: isAdmin,
  });

  const createUserMut = useMutation({
    mutationFn: createUser,
    onSuccess: () => {
      setNewEmail("");
      setNewName("");
      setNewPassword("");
      void queryClient.invalidateQueries({ queryKey: ["users"] });
      void queryClient.invalidateQueries({ queryKey: ["audit-logs"] });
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
      void queryClient.invalidateQueries({ queryKey: ["users"] });
      void queryClient.invalidateQueries({ queryKey: ["audit-logs"] });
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
        <h1 className="text-xl font-bold text-white">User &amp; Access Management</h1>
        <p className="text-xs text-slate-400">
          Role-Based Access Control (RBAC), user lifecycle management, password rotation, and
          security audit trail.
        </p>
      </div>

      {/* Current Session Summary + Role Matrix */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <UserCheck className="h-5 w-5 text-cyan-400" />
            <div>
              <div className="text-sm font-semibold text-white">
                {currentUser?.full_name} ({currentUser?.email})
              </div>
              <div className="text-slate-400">
                Active Role:{" "}
                <span className="font-mono uppercase text-cyan-300">{currentUser?.role}</span> •
                JWT in-memory + rotating HttpOnly refresh cookie
              </div>
            </div>
          </div>
          <div className="flex flex-wrap gap-2 text-[11px]">
            <span className="rounded bg-slate-950 px-2.5 py-1 text-slate-300 ring-1 ring-slate-800">
              admin: users, API keys, Slack/rules config, audit logs
            </span>
            <span className="rounded bg-slate-950 px-2.5 py-1 text-slate-300 ring-1 ring-slate-800">
              responder: acknowledge, investigate, resolve, silences, simulate
            </span>
            <span className="rounded bg-slate-950 px-2.5 py-1 text-slate-300 ring-1 ring-slate-800">
              viewer: read-only incidents, alerts &amp; analytics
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

      <div className="grid grid-cols-1 gap-6 xl:grid-cols-12">
        <section className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs xl:col-span-7">
          <div className="flex items-center gap-2 text-sm font-semibold text-white">
            <Shield className="h-4 w-4 text-cyan-400" />
            Team Directory ({users.length})
          </div>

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
                    <div className="sm:col-span-2 text-rose-300">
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
