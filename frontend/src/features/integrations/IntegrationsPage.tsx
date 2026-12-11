import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, BellOff, GitMerge, KeyRound, MessageSquare } from "lucide-react";

import { createApiKey, fetchApiKeys, revokeApiKey } from "../../api/auth";
import { fetchIntegrationsStatus } from "../../api/operations";
import { isOrgAdminUser, useAuthStore } from "../../stores/authStore";
import type { ApiKeyCreated } from "../../types/api";
import { CorrelationRulesPage } from "../rules/CorrelationRulesPage";
import { SilencesPage } from "../silences/SilencesPage";
import { PrometheusIntegrationPanel } from "./PrometheusIntegrationPanel";
import { SlackIntegrationPanel } from "./SlackIntegrationPanel";

type IntegrationsTab = "prometheus" | "slack" | "keys" | "rules" | "silences";

export function IntegrationsPage() {
  const queryClient = useQueryClient();
  const user = useAuthStore((s) => s.user);
  const organization = useAuthStore((s) => s.organization);
  const isAdmin = isOrgAdminUser(user, organization);

  const [tab, setTab] = useState<IntegrationsTab>("prometheus");
  const [keyName, setKeyName] = useState("");
  const [enableHmac, setEnableHmac] = useState(true);
  const [createdKey, setCreatedKey] = useState<ApiKeyCreated | null>(null);

  const { data: statusData, isLoading: statusLoading } = useQuery({
    queryKey: ["integrations-status"],
    queryFn: fetchIntegrationsStatus,
    refetchInterval: 15_000,
  });

  const { data: apiKeys = [], isLoading: keysLoading } = useQuery({
    queryKey: ["api-keys"],
    queryFn: fetchApiKeys,
    enabled: isAdmin,
  });

  const createKeyMut = useMutation({
    mutationFn: createApiKey,
    onSuccess: (created) => {
      setCreatedKey(created);
      setKeyName("");
      void queryClient.invalidateQueries({ queryKey: ["api-keys"] });
      void queryClient.invalidateQueries({ queryKey: ["integrations-status"] });
    },
  });

  const revokeMut = useMutation({
    mutationFn: revokeApiKey,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["api-keys"] });
      void queryClient.invalidateQueries({ queryKey: ["integrations-status"] });
    },
  });

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-white">API Integrations &amp; Routing</h1>
          <p className="text-xs text-slate-400">
            Configure Prometheus Alertmanager webhooks, Slack notifications, API keys, correlation
            rules, and maintenance silences.
          </p>
        </div>

        <div className="flex flex-wrap rounded-lg border border-slate-800 bg-slate-900 p-1 text-xs">
          <button
            type="button"
            onClick={() => setTab("prometheus")}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium ${
              tab === "prometheus"
                ? "bg-cyan-600 text-white"
                : "text-slate-400 hover:text-white"
            }`}
          >
            <Activity className="h-3.5 w-3.5" /> Prometheus
          </button>
          <button
            type="button"
            onClick={() => setTab("slack")}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium ${
              tab === "slack" ? "bg-cyan-600 text-white" : "text-slate-400 hover:text-white"
            }`}
          >
            <MessageSquare className="h-3.5 w-3.5" /> Slack
          </button>
          <button
            type="button"
            onClick={() => setTab("keys")}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium ${
              tab === "keys" ? "bg-cyan-600 text-white" : "text-slate-400 hover:text-white"
            }`}
          >
            <KeyRound className="h-3.5 w-3.5" /> API Keys
          </button>
          <button
            type="button"
            onClick={() => setTab("rules")}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium ${
              tab === "rules" ? "bg-cyan-600 text-white" : "text-slate-400 hover:text-white"
            }`}
          >
            <GitMerge className="h-3.5 w-3.5" /> Correlation Rules
          </button>
          <button
            type="button"
            onClick={() => setTab("silences")}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium ${
              tab === "silences" ? "bg-cyan-600 text-white" : "text-slate-400 hover:text-white"
            }`}
          >
            <BellOff className="h-3.5 w-3.5" /> Silences
          </button>
        </div>
      </div>

      {tab === "prometheus" ? (
        <PrometheusIntegrationPanel
          statusData={statusData?.prometheus}
          isLoading={statusLoading}
          onSwitchToKeysTab={() => setTab("keys")}
        />
      ) : tab === "slack" ? (
        <SlackIntegrationPanel slackData={statusData?.slack} isLoading={statusLoading} />
      ) : tab === "keys" ? (
        <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <h2 className="text-sm font-semibold text-white">Webhook API Keys</h2>
              <span className="rounded bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber-200">
                Legacy Compatibility
              </span>
            </div>
          </div>
          <p className="text-[11px] text-slate-400">
            Legacy direct webhook key management via <code className="text-cyan-300">/api-keys</code>.
            For new Prometheus Alertmanager integrations, prefer the{" "}
            <button
              type="button"
              onClick={() => setTab("prometheus")}
              className="text-cyan-300 underline hover:text-cyan-200"
            >
              Prometheus Alertmanager
            </button>{" "}
            portal tab which provides credential rotation and delivery history.
          </p>

          {!isAdmin ? (
            <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 text-slate-400">
              API key generation and revocation require the <code className="text-cyan-300">admin</code>{" "}
              role.
            </div>
          ) : (
            <>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  createKeyMut.mutate({ name: keyName, enable_hmac: enableHmac });
                }}
                className="flex flex-wrap items-center gap-2"
              >
                <input
                  required
                  value={keyName}
                  onChange={(e) => setKeyName(e.target.value)}
                  placeholder="Key name (e.g. Prod Alertmanager)"
                  className="min-w-[200px] flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-white"
                />
                <label className="flex items-center gap-1.5 text-slate-300">
                  <input
                    type="checkbox"
                    checked={enableHmac}
                    onChange={(e) => setEnableHmac(e.target.checked)}
                  />
                  HMAC Secret
                </label>
                <button
                  type="submit"
                  disabled={createKeyMut.isPending}
                  className="rounded-lg bg-cyan-600 px-3.5 py-2 font-semibold text-white hover:bg-cyan-500"
                >
                  Generate Key
                </button>
              </form>

              {createdKey ? (
                <div className="space-y-1 rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 font-mono text-[11px] text-emerald-200">
                  <div className="font-sans font-semibold">Save now (displayed once):</div>
                  <div className="break-all">Bearer Key: {createdKey.plaintext_key}</div>
                  {createdKey.hmac_secret ? (
                    <div className="break-all">HMAC Secret: {createdKey.hmac_secret}</div>
                  ) : null}
                </div>
              ) : null}

              {keysLoading ? (
                <div className="text-slate-400">Loading keys...</div>
              ) : (
                <div className="space-y-2">
                  {apiKeys.map((k) => (
                    <div
                      key={k.id}
                      className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950 p-3"
                    >
                      <div>
                        <div className="font-semibold text-white">{k.name}</div>
                        <div className="font-mono text-[11px] text-slate-400">
                          {k.key_prefix}*** • {k.has_hmac ? "HMAC" : "Bearer"} •{" "}
                          {k.is_active ? "active" : "revoked"}
                        </div>
                      </div>
                      {k.is_active ? (
                        <button
                          type="button"
                          onClick={() => revokeMut.mutate(k.id)}
                          className="rounded border border-rose-500/30 px-2.5 py-1 text-rose-300 hover:bg-rose-500/15"
                        >
                          Revoke
                        </button>
                      ) : null}
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      ) : tab === "rules" ? (
        <CorrelationRulesPage />
      ) : (
        <SilencesPage />
      )}
    </div>
  );
}
