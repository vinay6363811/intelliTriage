import { useEffect, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { Activity, Lock, Mail, WifiOff } from "lucide-react";

import { loginRequest } from "../../api/auth";
import { ApiError } from "../../api/client";
import { useAuthStore } from "../../stores/authStore";

export function LoginPage() {
  const location = useLocation();
  const stateEmail = (location.state as { email?: string } | null)?.email;
  const [email, setEmail] = useState(stateEmail ?? "admin@intellitriage.local");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [isOffline, setIsOffline] = useState(() =>
    typeof navigator !== "undefined" ? !navigator.onLine : false,
  );
  const setSession = useAuthStore((s) => s.setSession);
  const navigate = useNavigate();

  useEffect(() => {
    const onOnline = () => setIsOffline(false);
    const onOffline = () => setIsOffline(true);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const res = await loginRequest(email, password);
      const org = res.organization ?? res.user.organization ?? null;
      setSession(res.access_token, res.user, org);
      if (
        org &&
        !org.onboarding_completed &&
        (org.my_role === "org_admin" || res.user.role === "admin")
      ) {
        navigate("/onboarding", { replace: true });
      } else {
        navigate("/dashboard", { replace: true });
      }
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.message);
      } else {
        setError("Unable to reach IntelliTriage API");
      }
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-950 px-4">
      <div className="w-full max-w-md rounded-2xl border border-slate-800 bg-slate-900/80 p-8 shadow-2xl">
        <div className="mb-6 flex items-center gap-3">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-cyan-500/15 ring-1 ring-cyan-500/30">
            <Activity className="h-6 w-6 text-cyan-400" />
          </div>
          <div>
            <h1 className="text-xl font-bold text-white">IntelliTriage</h1>
            <p className="text-xs text-slate-400">DevOps Incident & Alert Correlation</p>
          </div>
        </div>

        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
          {isOffline ? (
            <div
              data-testid="login-offline-banner"
              className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200"
            >
              <WifiOff className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
              <span>
                You are currently offline. Live FastAPI authentication and incident updates resume
                once connectivity is restored.
              </span>
            </div>
          ) : null}

          <div>
            <label className="mb-1.5 block text-xs font-medium text-slate-300">Work Email</label>
            <div className="relative">
              <Mail className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 text-sm text-white focus:border-cyan-500 focus:outline-none"
                placeholder="oncall@company.com"
              />
            </div>
          </div>

          <div>
            <label className="mb-1.5 block text-xs font-medium text-slate-300">Password</label>
            <div className="relative">
              <Lock className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
              <input
                type="password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 text-sm text-white focus:border-cyan-500 focus:outline-none"
                placeholder="Enter password"
              />
            </div>
          </div>

          {error ? (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              {error}
            </div>
          ) : null}

          <button
            type="submit"
            disabled={loading}
            className="w-full min-h-[44px] rounded-lg bg-cyan-600 px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-cyan-500 disabled:opacity-50"
          >
            {loading ? "Signing in..." : "Sign In to Incident Console"}
          </button>
        </form>

        <div className="mt-5 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800 pt-4 text-xs text-slate-400">
          <Link to="/register" className="font-medium text-cyan-400 hover:text-cyan-300">
            Register New Company
          </Link>
          <div className="flex items-center gap-3">
            <Link to="/verify-email" className="hover:text-slate-200">
              Verify Email
            </Link>
            <Link to="/accept-invite" className="hover:text-slate-200">
              Accept Invite
            </Link>
            <Link to="/forgot-password" className="hover:text-slate-200">
              Forgot Password?
            </Link>
          </div>
        </div>
      </div>
    </div>
  );
}
