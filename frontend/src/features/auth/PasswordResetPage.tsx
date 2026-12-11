import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Activity, AlertTriangle, CheckCircle2, KeyRound, Lock, Mail } from "lucide-react";

import { confirmPasswordReset, requestPasswordReset } from "../../api/auth";
import { ApiError } from "../../api/client";
import type { GenericAcceptedResponse } from "../../types/api";

export function PasswordResetPage({
  defaultMode = "request",
}: {
  defaultMode?: "request" | "confirm";
}) {
  const [searchParams] = useSearchParams();
  const queryToken = searchParams.get("token") || "";
  const [mode, setMode] = useState<"request" | "confirm">(
    queryToken ? "confirm" : defaultMode,
  );

  const [email, setEmail] = useState("");
  const [requestLoading, setRequestLoading] = useState(false);
  const [requestError, setRequestError] = useState<string | null>(null);
  const [requestResult, setRequestResult] = useState<GenericAcceptedResponse | null>(null);

  const [token, setToken] = useState(queryToken);
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [confirmLoading, setConfirmLoading] = useState(false);
  const [confirmError, setConfirmError] = useState<string | null>(null);
  const [confirmSuccess, setConfirmSuccess] = useState(false);

  const handleRequestSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setRequestError(null);
    setRequestResult(null);
    setRequestLoading(true);
    try {
      const res = await requestPasswordReset(email.trim());
      setRequestResult(res);
    } catch (err) {
      if (err instanceof ApiError) {
        setRequestError(err.message);
      } else {
        setRequestError("Unable to reach IntelliTriage API");
      }
    } finally {
      setRequestLoading(false);
    }
  };

  const handleConfirmSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setConfirmError(null);
    if (newPassword !== confirmPassword) {
      setConfirmError("Passwords do not match");
      return;
    }
    setConfirmLoading(true);
    try {
      await confirmPasswordReset({ token: token.trim(), new_password: newPassword });
      setConfirmSuccess(true);
    } catch (err) {
      if (err instanceof ApiError) {
        setConfirmError(err.message);
      } else {
        setConfirmError("Unable to reach IntelliTriage API");
      }
    } finally {
      setConfirmLoading(false);
    }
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
              <h1 className="text-xl font-bold text-white">Password Reset</h1>
              <p className="text-xs text-slate-400">Recover access securely</p>
            </div>
          </div>
          <Link to="/login" className="text-xs font-medium text-cyan-400 hover:text-cyan-300">
            Sign In
          </Link>
        </div>

        <div className="grid grid-cols-2 gap-2 rounded-lg border border-slate-800 bg-slate-950 p-1 text-xs">
          <button
            type="button"
            onClick={() => setMode("request")}
            className={`rounded-md py-2 font-medium transition ${
              mode === "request" ? "bg-cyan-600 text-white" : "text-slate-400 hover:text-white"
            }`}
          >
            Request Reset
          </button>
          <button
            type="button"
            onClick={() => setMode("confirm")}
            className={`rounded-md py-2 font-medium transition ${
              mode === "confirm" ? "bg-cyan-600 text-white" : "text-slate-400 hover:text-white"
            }`}
          >
            Enter Reset Token
          </button>
        </div>

        {mode === "request" ? (
          <form onSubmit={(e) => void handleRequestSubmit(e)} className="space-y-4">
            <div>
              <label
                htmlFor="reset-email-input"
                className="mb-1.5 block text-xs font-medium text-slate-300"
              >
                Account Email
              </label>
              <div className="relative">
                <Mail className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                <input
                  id="reset-email-input"
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="oncall@company.com"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 text-sm text-white focus:border-cyan-500 focus:outline-none"
                />
              </div>
            </div>

            {requestError ? (
              <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                {requestError}
              </div>
            ) : null}

            {requestResult ? (
              <div
                data-testid="password-reset-request-result"
                className={`rounded-xl border p-3 text-xs leading-relaxed ${
                  requestResult.email_sent
                    ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-100"
                    : "border-amber-500/40 bg-amber-500/10 text-amber-100"
                }`}
              >
                <div className="mb-1 flex items-center gap-1.5 font-semibold">
                  {requestResult.email_sent ? (
                    <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                  ) : (
                    <AlertTriangle className="h-4 w-4 text-amber-400" />
                  )}
                  <span>
                    {requestResult.email_sent
                      ? "Reset Instructions Sent"
                      : "SMTP Not Configured — No Email Sent"}
                  </span>
                </div>
                <p>{requestResult.message}</p>
              </div>
            ) : null}

            <button
              type="submit"
              disabled={requestLoading}
              className="min-h-[44px] w-full rounded-lg bg-cyan-600 px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-cyan-500 disabled:opacity-50"
            >
              {requestLoading ? "Submitting..." : "Send Password Reset Instructions"}
            </button>
          </form>
        ) : confirmSuccess ? (
          <div className="space-y-4" data-testid="password-reset-confirmed">
            <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 text-xs text-emerald-100">
              <div className="mb-1 flex items-center gap-2 font-semibold">
                <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                <span>Password Updated</span>
              </div>
              <p>Your password has been updated and prior active sessions were revoked.</p>
            </div>
            <Link
              to="/login"
              className="flex min-h-[44px] w-full items-center justify-center rounded-lg bg-cyan-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-cyan-500"
            >
              Sign In with New Password
            </Link>
          </div>
        ) : (
          <form onSubmit={(e) => void handleConfirmSubmit(e)} className="space-y-4">
            <div>
              <label
                htmlFor="reset-token-input"
                className="mb-1.5 block text-xs font-medium text-slate-300"
              >
                Reset Token
              </label>
              <div className="relative">
                <KeyRound className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                <input
                  id="reset-token-input"
                  type="text"
                  required
                  minLength={16}
                  value={token}
                  onChange={(e) => setToken(e.target.value)}
                  placeholder="Paste reset token"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 font-mono text-xs text-white focus:border-cyan-500 focus:outline-none"
                />
              </div>
            </div>

            <div>
              <label
                htmlFor="reset-new-password"
                className="mb-1.5 block text-xs font-medium text-slate-300"
              >
                New Password
              </label>
              <div className="relative">
                <Lock className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                <input
                  id="reset-new-password"
                  type="password"
                  required
                  minLength={10}
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  placeholder="Min 10 chars with upper, lower, digit, symbol"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 text-sm text-white focus:border-cyan-500 focus:outline-none"
                />
              </div>
            </div>

            <div>
              <label
                htmlFor="reset-confirm-password"
                className="mb-1.5 block text-xs font-medium text-slate-300"
              >
                Confirm New Password
              </label>
              <div className="relative">
                <Lock className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                <input
                  id="reset-confirm-password"
                  type="password"
                  required
                  minLength={10}
                  value={confirmPassword}
                  onChange={(e) => setConfirmPassword(e.target.value)}
                  placeholder="Repeat new password"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 text-sm text-white focus:border-cyan-500 focus:outline-none"
                />
              </div>
            </div>

            {confirmError ? (
              <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                {confirmError}
              </div>
            ) : null}

            <button
              type="submit"
              disabled={confirmLoading}
              className="min-h-[44px] w-full rounded-lg bg-cyan-600 px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-cyan-500 disabled:opacity-50"
            >
              {confirmLoading ? "Updating Password..." : "Reset Password"}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
