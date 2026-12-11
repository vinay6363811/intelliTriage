import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import {
  Activity,
  Building2,
  CheckCircle2,
  KeyRound,
  Lock,
  ShieldCheck,
  UserPlus,
} from "lucide-react";

import {
  acceptInvitationRequest,
  previewInvitationRequest,
  switchOrganizationRequest,
} from "../../api/auth";
import { ApiError } from "../../api/client";
import { useAuthStore } from "../../stores/authStore";
import type { InvitationAcceptResponse, InvitationPreviewResponse } from "../../types/api";

const inFlightPreviews = new Map<string, Promise<InvitationPreviewResponse>>();

function previewOnce(token: string): Promise<InvitationPreviewResponse> {
  const existing = inFlightPreviews.get(token);
  if (existing) return existing;
  const req = previewInvitationRequest(token).finally(() => {
    inFlightPreviews.delete(token);
  });
  inFlightPreviews.set(token, req);
  return req;
}

export function AcceptInvitePage() {
  const [searchParams] = useSearchParams();
  const initialToken = searchParams.get("token") || "";
  const navigate = useNavigate();

  const currentUser = useAuthStore((s) => s.user);
  const accessToken = useAuthStore((s) => s.accessToken);
  const setSession = useAuthStore((s) => s.setSession);

  const [token, setToken] = useState(initialToken);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [preview, setPreview] = useState<InvitationPreviewResponse | null>(null);

  const [fullName, setFullName] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [accepting, setAccepting] = useState(false);
  const [acceptError, setAcceptError] = useState<string | null>(null);
  const [accepted, setAccepted] = useState<InvitationAcceptResponse | null>(null);
  const [switching, setSwitching] = useState(false);

  const loadPreview = async (rawToken: string) => {
    const clean = rawToken.trim();
    if (!clean) return;
    setPreviewError(null);
    setLoadingPreview(true);
    try {
      const res = await previewOnce(clean);
      setPreview(res);
    } catch (err) {
      setPreview(null);
      setPreviewError(err instanceof ApiError ? err.message : "Unable to verify invitation token");
    } finally {
      setLoadingPreview(false);
    }
  };

  useEffect(() => {
    if (initialToken) {
      void loadPreview(initialToken);
    }
  }, [initialToken]);

  const signedInMatchesInvite =
    Boolean(accessToken && currentUser && preview) &&
    currentUser!.email.toLowerCase() === preview!.email.toLowerCase();

  const handleAccept = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!preview) return;
    setAcceptError(null);

    if (!preview.existing_user_exists && password !== confirmPassword) {
      setAcceptError("Passwords do not match");
      return;
    }

    setAccepting(true);
    try {
      const res = await acceptInvitationRequest({
        token: token.trim(),
        full_name: preview.existing_user_exists ? undefined : fullName.trim(),
        password: signedInMatchesInvite ? undefined : password,
      });
      setAccepted(res);
    } catch (err) {
      setAcceptError(err instanceof ApiError ? err.message : "Failed to accept invitation");
    } finally {
      setAccepting(false);
    }
  };

  const handleEnterJoinedWorkspace = async () => {
    if (!accepted) return;
    if (accessToken && currentUser?.email.toLowerCase() === accepted.email.toLowerCase()) {
      setSwitching(true);
      try {
        const res = await switchOrganizationRequest(accepted.organization_id);
        setSession(res.access_token, res.user, res.organization ?? null);
        navigate("/dashboard", { replace: true });
        return;
      } catch {
        // Fallback to login if session switch requires fresh login
      } finally {
        setSwitching(false);
      }
    }
    navigate("/login", { state: { email: accepted.email } });
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-950 px-4 py-10">
      <div className="w-full max-w-md space-y-5 rounded-2xl border border-slate-800 bg-slate-900/80 p-8 shadow-2xl">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-cyan-500/15 ring-1 ring-cyan-500/30">
              <Activity className="h-6 w-6 text-cyan-400" />
            </div>
            <div>
              <h1 className="text-xl font-bold text-white">Accept Team Invitation</h1>
              <p className="text-xs text-slate-400">Join an IntelliTriage workspace</p>
            </div>
          </div>
          <Link to="/login" className="text-xs font-medium text-cyan-400 hover:text-cyan-300">
            Sign In
          </Link>
        </div>

        {accepted ? (
          <div className="space-y-4" data-testid="invite-accepted-panel">
            <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 text-xs text-emerald-100">
              <div className="mb-1.5 flex items-center gap-2 font-semibold">
                <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                <span>Membership Activated</span>
              </div>
              <p>{accepted.message}</p>
              <div className="mt-2 space-y-1 border-t border-emerald-500/20 pt-2 text-[11px] text-emerald-200">
                <div>
                  Organization: <strong>{accepted.organization_name}</strong> (
                  <code>{accepted.organization_slug}</code>)
                </div>
                <div>
                  Account: <strong>{accepted.email}</strong>
                </div>
                <div>
                  Role: <strong className="uppercase">{accepted.role}</strong>
                </div>
              </div>
            </div>
            <button
              type="button"
              disabled={switching}
              onClick={() => void handleEnterJoinedWorkspace()}
              className="min-h-[44px] w-full rounded-lg bg-cyan-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-cyan-500"
            >
              {accessToken && currentUser?.email.toLowerCase() === accepted.email.toLowerCase()
                ? switching
                  ? "Switching Workspace..."
                  : `Switch to ${accepted.organization_name}`
                : "Sign In to Workspace"}
            </button>
          </div>
        ) : !preview ? (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void loadPreview(token);
            }}
            className="space-y-4"
          >
            <div>
              <label
                htmlFor="invite-token-input"
                className="mb-1.5 block text-xs font-medium text-slate-300"
              >
                Invitation Token
              </label>
              <div className="relative">
                <KeyRound className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                <input
                  id="invite-token-input"
                  type="text"
                  required
                  minLength={16}
                  value={token}
                  onChange={(e) => setToken(e.target.value)}
                  placeholder="Paste invitation token"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 font-mono text-xs text-white focus:border-cyan-500 focus:outline-none"
                />
              </div>
            </div>

            {previewError ? (
              <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                {previewError}
              </div>
            ) : null}

            <button
              type="submit"
              disabled={loadingPreview}
              className="min-h-[44px] w-full rounded-lg bg-cyan-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
            >
              {loadingPreview ? "Checking Invitation..." : "Inspect Invitation"}
            </button>
          </form>
        ) : (
          <form onSubmit={(e) => void handleAccept(e)} className="space-y-4 text-xs">
            <div
              data-testid="invite-preview-card"
              className="space-y-1.5 rounded-xl border border-slate-700 bg-slate-950 p-4"
            >
              <div className="flex items-center gap-2 font-semibold text-white">
                <Building2 className="h-4 w-4 text-cyan-400" />
                <span>{preview.organization_name}</span>
                <code className="text-[11px] text-cyan-300">({preview.organization_slug})</code>
              </div>
              <div className="text-slate-300">
                Invited Email: <strong>{preview.email}</strong>
              </div>
              <div className="flex items-center gap-1.5 text-slate-300">
                <ShieldCheck className="h-3.5 w-3.5 text-cyan-400" />
                Assigned Organization Role:{" "}
                <strong className="uppercase text-cyan-300">{preview.role}</strong>
              </div>
            </div>

            {preview.existing_user_exists ? (
              signedInMatchesInvite ? (
                <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-emerald-100">
                  Signed in as <strong>{currentUser?.email}</strong>. Click below to link your
                  account to <strong>{preview.organization_name}</strong>.
                </div>
              ) : (
                <div>
                  <div className="mb-2 rounded-lg border border-amber-500/30 bg-amber-500/10 p-2.5 text-amber-100">
                    An IntelliTriage account already exists for <strong>{preview.email}</strong>.
                    Verify your existing account password below to join{" "}
                    <strong>{preview.organization_name}</strong>.
                  </div>
                  <label
                    htmlFor="invite-existing-password"
                    className="mb-1.5 block font-medium text-slate-300"
                  >
                    Existing Account Password
                  </label>
                  <div className="relative">
                    <Lock className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                    <input
                      id="invite-existing-password"
                      type="password"
                      required
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder="Enter your existing password"
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 text-sm text-white focus:border-cyan-500 focus:outline-none"
                    />
                  </div>
                </div>
              )
            ) : (
              <>
                <div>
                  <label
                    htmlFor="invite-full-name"
                    className="mb-1.5 block font-medium text-slate-300"
                  >
                    Your Full Name
                  </label>
                  <div className="relative">
                    <UserPlus className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                    <input
                      id="invite-full-name"
                      type="text"
                      required
                      minLength={2}
                      value={fullName}
                      onChange={(e) => setFullName(e.target.value)}
                      placeholder="Aarav Mehta"
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 text-sm text-white focus:border-cyan-500 focus:outline-none"
                    />
                  </div>
                </div>

                <div>
                  <label
                    htmlFor="invite-new-password"
                    className="mb-1.5 block font-medium text-slate-300"
                  >
                    Create Password
                  </label>
                  <div className="relative">
                    <Lock className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                    <input
                      id="invite-new-password"
                      type="password"
                      required
                      minLength={10}
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder="Min 10 chars with upper, lower, digit, symbol"
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 text-sm text-white focus:border-cyan-500 focus:outline-none"
                    />
                  </div>
                </div>

                <div>
                  <label
                    htmlFor="invite-confirm-password"
                    className="mb-1.5 block font-medium text-slate-300"
                  >
                    Confirm Password
                  </label>
                  <div className="relative">
                    <Lock className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                    <input
                      id="invite-confirm-password"
                      type="password"
                      required
                      minLength={10}
                      value={confirmPassword}
                      onChange={(e) => setConfirmPassword(e.target.value)}
                      placeholder="Repeat password"
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 text-sm text-white focus:border-cyan-500 focus:outline-none"
                    />
                  </div>
                </div>
              </>
            )}

            {acceptError ? (
              <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-rose-200">
                {acceptError}
              </div>
            ) : null}

            <button
              type="submit"
              disabled={accepting}
              className="min-h-[44px] w-full rounded-lg bg-cyan-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
            >
              {accepting
                ? "Activating Membership..."
                : preview.existing_user_exists
                  ? `Join ${preview.organization_name}`
                  : "Create Account & Join Organization"}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
