import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Activity, CheckCircle2, KeyRound, Mail, RefreshCw } from "lucide-react";

import { resendVerificationRequest, verifyEmailRequest } from "../../api/auth";
import { ApiError } from "../../api/client";
import type { GenericAcceptedResponse, VerifyEmailResponse } from "../../types/api";

const inFlightVerifications = new Map<string, Promise<VerifyEmailResponse>>();

function verifyOnce(token: string): Promise<VerifyEmailResponse> {
  const existing = inFlightVerifications.get(token);
  if (existing) {
    return existing;
  }
  const req = verifyEmailRequest(token).finally(() => {
    inFlightVerifications.delete(token);
  });
  inFlightVerifications.set(token, req);
  return req;
}

export function VerifyEmailPage() {
  const [searchParams] = useSearchParams();
  const initialToken = searchParams.get("token") || "";

  const [token, setToken] = useState(initialToken);
  const [verifying, setVerifying] = useState(false);
  const [verifyError, setVerifyError] = useState<string | null>(null);
  const [verifiedData, setVerifiedData] = useState<VerifyEmailResponse | null>(null);

  const [resendEmail, setResendEmail] = useState("");
  const [resending, setResending] = useState(false);
  const [resendResult, setResendResult] = useState<GenericAcceptedResponse | null>(null);
  const [resendError, setResendError] = useState<string | null>(null);

  const runVerification = async (rawToken: string) => {
    const clean = rawToken.trim();
    if (!clean) return;
    setVerifyError(null);
    setVerifying(true);
    try {
      const res = await verifyOnce(clean);
      setVerifiedData(res);
    } catch (err) {
      if (err instanceof ApiError) {
        setVerifyError(err.message);
      } else {
        setVerifyError("Unable to reach IntelliTriage API");
      }
    } finally {
      setVerifying(false);
    }
  };

  useEffect(() => {
    if (initialToken) {
      void runVerification(initialToken);
    }
  }, [initialToken]);

  const handleManualVerify = (e: React.FormEvent) => {
    e.preventDefault();
    void runVerification(token);
  };

  const handleResend = async (e: React.FormEvent) => {
    e.preventDefault();
    setResendError(null);
    setResendResult(null);
    setResending(true);
    try {
      const res = await resendVerificationRequest(resendEmail.trim());
      setResendResult(res);
    } catch (err) {
      if (err instanceof ApiError) {
        setResendError(err.message);
      } else {
        setResendError("Unable to reach IntelliTriage API");
      }
    } finally {
      setResending(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-950 px-4 py-10">
      <div className="w-full max-w-md space-y-6 rounded-2xl border border-slate-800 bg-slate-900/80 p-8 shadow-2xl">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-cyan-500/15 ring-1 ring-cyan-500/30">
              <Activity className="h-6 w-6 text-cyan-400" />
            </div>
            <div>
              <h1 className="text-xl font-bold text-white">Verify Company Email</h1>
              <p className="text-xs text-slate-400">Activate your IntelliTriage workspace</p>
            </div>
          </div>
          <Link to="/login" className="text-xs font-medium text-cyan-400 hover:text-cyan-300">
            Sign In
          </Link>
        </div>

        {verifiedData ? (
          <div className="space-y-4" data-testid="email-verified-panel">
            <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 text-xs text-emerald-100">
              <div className="mb-1.5 flex items-center gap-2 font-semibold">
                <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                <span>Workspace Activated</span>
              </div>
              <p>{verifiedData.message}</p>
              <div className="mt-3 space-y-1 border-t border-emerald-500/20 pt-2 text-[11px] text-emerald-200">
                <div>
                  Company: <strong>{verifiedData.organization.name}</strong> (
                  <code>{verifiedData.organization.slug}</code>)
                </div>
                <div>
                  Admin Email: <strong>{verifiedData.admin_email}</strong>
                </div>
                <div>
                  Assigned Role: <strong>{verifiedData.organization.my_role || "org_admin"}</strong>
                </div>
              </div>
            </div>

            <Link
              to="/login"
              state={{ email: verifiedData.admin_email }}
              className="flex min-h-[44px] w-full items-center justify-center rounded-lg bg-cyan-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-cyan-500"
            >
              Sign In to Company Onboarding
            </Link>
          </div>
        ) : (
          <>
            <form onSubmit={handleManualVerify} className="space-y-4">
              <div>
                <label
                  htmlFor="verify-token-input"
                  className="mb-1.5 block text-xs font-medium text-slate-300"
                >
                  Verification Token
                </label>
                <div className="relative">
                  <KeyRound className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                  <input
                    id="verify-token-input"
                    type="text"
                    required
                    minLength={16}
                    value={token}
                    onChange={(e) => setToken(e.target.value)}
                    placeholder="Paste verification token"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 font-mono text-xs text-white focus:border-cyan-500 focus:outline-none"
                  />
                </div>
              </div>

              {verifyError ? (
                <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                  {verifyError}
                </div>
              ) : null}

              <button
                type="submit"
                disabled={verifying}
                className="min-h-[44px] w-full rounded-lg bg-cyan-600 px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-cyan-500 disabled:opacity-50"
              >
                {verifying ? "Verifying Token..." : "Verify Email & Activate Workspace"}
              </button>
            </form>

            <div className="border-t border-slate-800 pt-4">
              <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-slate-300">
                <RefreshCw className="h-3.5 w-3.5 text-cyan-400" />
                Resend Verification Email
              </div>
              <form onSubmit={(e) => void handleResend(e)} className="space-y-2.5">
                <div className="relative">
                  <Mail className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
                  <input
                    type="email"
                    required
                    value={resendEmail}
                    onChange={(e) => setResendEmail(e.target.value)}
                    placeholder="Official work email used to register"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2 pl-10 pr-3 text-xs text-white focus:border-cyan-500 focus:outline-none"
                  />
                </div>
                {resendError ? (
                  <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                    {resendError}
                  </div>
                ) : null}
                {resendResult ? (
                  <div
                    className={`rounded-lg border px-3 py-2 text-xs ${
                      resendResult.email_sent
                        ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
                        : "border-amber-500/40 bg-amber-500/10 text-amber-200"
                    }`}
                  >
                    {resendResult.message}
                  </div>
                ) : null}
                <button
                  type="submit"
                  disabled={resending}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
                >
                  {resending ? "Sending..." : "Request New Verification Email"}
                </button>
              </form>
            </div>
          </>
        )}

        <div className="flex items-center justify-between text-xs text-slate-400">
          <Link to="/register" className="text-cyan-400 hover:text-cyan-300">
            Register New Company
          </Link>
          <Link to="/login" className="hover:text-slate-200">
            Back to Login
          </Link>
        </div>
      </div>
    </div>
  );
}
