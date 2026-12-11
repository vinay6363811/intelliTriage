import { useState } from "react";
import { Link } from "react-router-dom";
import {
  Activity,
  AlertTriangle,
  Building2,
  CheckCircle2,
  Globe,
  Lock,
  Mail,
  User as UserIcon,
} from "lucide-react";

import { registerCompanyRequest } from "../../api/auth";
import { ApiError } from "../../api/client";
import type { CompanyRegisterResponse } from "../../types/api";

function deriveSlug(name: string): string {
  return name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .replace(/-{2,}/g, "-")
    .slice(0, 64);
}

export function RegisterCompanyPage() {
  const [companyName, setCompanyName] = useState("");
  const [companySlug, setCompanySlug] = useState("");
  const [slugEdited, setSlugEdited] = useState(false);
  const [adminName, setAdminName] = useState("");
  const [officialEmail, setOfficialEmail] = useState("");
  const [password, setPassword] = useState("");
  const [industry, setIndustry] = useState("");
  const [companySize, setCompanySize] = useState("11-50");
  const [timezone, setTimezone] = useState("UTC");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<CompanyRegisterResponse | null>(null);

  const handleCompanyNameChange = (val: string) => {
    setCompanyName(val);
    if (!slugEdited) {
      setCompanySlug(deriveSlug(val));
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const res = await registerCompanyRequest({
        company_name: companyName.trim(),
        company_slug: companySlug.trim() || undefined,
        official_email: officialEmail.trim(),
        admin_name: adminName.trim(),
        password,
        industry: industry.trim() || undefined,
        company_size: companySize || undefined,
        timezone: timezone.trim() || "UTC",
      });
      setResult(res);
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.message);
      } else {
        setError("Unable to reach IntelliTriage API");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-950 px-4 py-10">
      <div className="w-full max-w-xl rounded-2xl border border-slate-800 bg-slate-900/80 p-8 shadow-2xl">
        <div className="mb-6 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-cyan-500/15 ring-1 ring-cyan-500/30">
              <Activity className="h-6 w-6 text-cyan-400" />
            </div>
            <div>
              <h1 className="text-xl font-bold text-white">Register Company Workspace</h1>
              <p className="text-xs text-slate-400">
                Provision an isolated IntelliTriage organization with an admin account
              </p>
            </div>
          </div>
          <Link
            to="/login"
            className="text-xs font-medium text-cyan-400 hover:text-cyan-300"
          >
            Sign In
          </Link>
        </div>

        {result ? (
          <div className="space-y-4" data-testid="company-registration-result">
            <div
              className={`rounded-xl border p-4 text-xs leading-relaxed ${
                result.email_sent
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-100"
                  : "border-amber-500/40 bg-amber-500/10 text-amber-100"
              }`}
            >
              <div className="mb-1.5 flex items-center gap-2 font-semibold">
                {result.email_sent ? (
                  <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                ) : (
                  <AlertTriangle className="h-4 w-4 text-amber-400" />
                )}
                <span>
                  {result.email_sent
                    ? "Verification Email Dispatched"
                    : "Email Verification Required (No SMTP Provider Configured)"}
                </span>
              </div>
              <p>{result.message}</p>
            </div>

            {result.dev_verification_token ? (
              <div
                data-testid="dev-verification-preview"
                className="space-y-3 rounded-xl border border-slate-700 bg-slate-950 p-4 text-xs"
              >
                <div className="font-semibold text-slate-200">
                  Local / Unconfigured-SMTP Verification Token
                </div>
                <p className="text-slate-400">
                  Because <code>SMTP_HOST</code> is not configured on this server, no email was sent.
                  Use this token to complete email verification before signing in:
                </p>
                <code className="block break-all rounded-lg border border-slate-800 bg-slate-900 p-2.5 font-mono text-[11px] text-cyan-300">
                  {result.dev_verification_token}
                </code>
                <div className="flex flex-wrap gap-2 pt-1">
                  <Link
                    to={
                      result.verification_path ||
                      `/verify-email?token=${encodeURIComponent(result.dev_verification_token)}`
                    }
                    className="inline-flex items-center rounded-lg bg-cyan-600 px-4 py-2 font-semibold text-white hover:bg-cyan-500"
                  >
                    Verify Email Now
                  </Link>
                  <button
                    type="button"
                    onClick={() => {
                      setResult(null);
                      setPassword("");
                    }}
                    className="rounded-lg border border-slate-700 px-3 py-2 text-slate-300 hover:bg-slate-800"
                  >
                    Register Another Workspace
                  </button>
                </div>
              </div>
            ) : (
              <div className="flex flex-wrap gap-2">
                <Link
                  to="/verify-email"
                  className="inline-flex items-center rounded-lg bg-cyan-600 px-4 py-2 text-xs font-semibold text-white hover:bg-cyan-500"
                >
                  Enter Verification Token
                </Link>
                <Link
                  to="/login"
                  className="inline-flex items-center rounded-lg border border-slate-700 px-4 py-2 text-xs text-slate-200 hover:bg-slate-800"
                >
                  Return to Login
                </Link>
              </div>
            )}
          </div>
        ) : (
          <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div>
                <label
                  htmlFor="reg-company-name"
                  className="mb-1.5 block text-xs font-medium text-slate-300"
                >
                  Company Name
                </label>
                <div className="relative">
                  <Building2 className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                  <input
                    id="reg-company-name"
                    type="text"
                    required
                    minLength={2}
                    maxLength={128}
                    value={companyName}
                    onChange={(e) => handleCompanyNameChange(e.target.value)}
                    placeholder="Acme Cloud Ops"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 text-sm text-white focus:border-cyan-500 focus:outline-none"
                  />
                </div>
              </div>

              <div>
                <label
                  htmlFor="reg-company-slug"
                  className="mb-1.5 block text-xs font-medium text-slate-300"
                >
                  Workspace Slug (optional)
                </label>
                <div className="relative">
                  <Globe className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                  <input
                    id="reg-company-slug"
                    type="text"
                    maxLength={64}
                    value={companySlug}
                    onChange={(e) => {
                      setSlugEdited(true);
                      setCompanySlug(e.target.value.toLowerCase());
                    }}
                    placeholder="acme-cloud-ops"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 font-mono text-sm text-white focus:border-cyan-500 focus:outline-none"
                  />
                </div>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div>
                <label
                  htmlFor="reg-admin-name"
                  className="mb-1.5 block text-xs font-medium text-slate-300"
                >
                  Administrator Full Name
                </label>
                <div className="relative">
                  <UserIcon className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                  <input
                    id="reg-admin-name"
                    type="text"
                    required
                    minLength={2}
                    maxLength={255}
                    value={adminName}
                    onChange={(e) => setAdminName(e.target.value)}
                    placeholder="Priya Nair"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 text-sm text-white focus:border-cyan-500 focus:outline-none"
                  />
                </div>
              </div>

              <div>
                <label
                  htmlFor="reg-official-email"
                  className="mb-1.5 block text-xs font-medium text-slate-300"
                >
                  Official Work Email
                </label>
                <div className="relative">
                  <Mail className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                  <input
                    id="reg-official-email"
                    type="email"
                    required
                    value={officialEmail}
                    onChange={(e) => setOfficialEmail(e.target.value)}
                    placeholder="sre-lead@acme.io"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 text-sm text-white focus:border-cyan-500 focus:outline-none"
                  />
                </div>
              </div>
            </div>

            <div>
              <label
                htmlFor="reg-password"
                className="mb-1.5 block text-xs font-medium text-slate-300"
              >
                Admin Password
              </label>
              <div className="relative">
                <Lock className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-500" />
                <input
                  id="reg-password"
                  type="password"
                  required
                  minLength={10}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Min 10 chars with upper, lower, digit, symbol"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-3 text-sm text-white focus:border-cyan-500 focus:outline-none"
                />
              </div>
              <p className="mt-1 text-[11px] text-slate-400">
                Requires at least 10 characters including uppercase, lowercase, digit, and special
                character.
              </p>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
              <div>
                <label
                  htmlFor="reg-industry"
                  className="mb-1.5 block text-xs font-medium text-slate-300"
                >
                  Industry (optional)
                </label>
                <input
                  id="reg-industry"
                  type="text"
                  maxLength={128}
                  value={industry}
                  onChange={(e) => setIndustry(e.target.value)}
                  placeholder="FinTech / SaaS"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white focus:border-cyan-500 focus:outline-none"
                />
              </div>
              <div>
                <label
                  htmlFor="reg-company-size"
                  className="mb-1.5 block text-xs font-medium text-slate-300"
                >
                  Team Size
                </label>
                <select
                  id="reg-company-size"
                  value={companySize}
                  onChange={(e) => setCompanySize(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white focus:border-cyan-500 focus:outline-none"
                >
                  <option value="1-10">1-10 employees</option>
                  <option value="11-50">11-50 employees</option>
                  <option value="51-200">51-200 employees</option>
                  <option value="201-1000">201-1000 employees</option>
                  <option value="1000+">1000+ employees</option>
                </select>
              </div>
              <div>
                <label
                  htmlFor="reg-timezone"
                  className="mb-1.5 block text-xs font-medium text-slate-300"
                >
                  Timezone
                </label>
                <input
                  id="reg-timezone"
                  type="text"
                  maxLength={64}
                  value={timezone}
                  onChange={(e) => setTimezone(e.target.value)}
                  placeholder="UTC"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white focus:border-cyan-500 focus:outline-none"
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
              disabled={submitting}
              className="min-h-[44px] w-full rounded-lg bg-cyan-600 px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-cyan-500 disabled:opacity-50"
            >
              {submitting ? "Submitting Registration..." : "Create Company Workspace"}
            </button>

            <div className="flex flex-wrap items-center justify-between gap-2 pt-1 text-xs text-slate-400">
              <Link to="/verify-email" className="text-cyan-400 hover:text-cyan-300">
                Have a verification token?
              </Link>
              <Link to="/login" className="hover:text-slate-200">
                Existing company admin? Sign in
              </Link>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
