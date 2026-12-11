import { useEffect } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { refreshAccessToken } from "../api/client";
import { AppShell } from "../components/layout/AppShell";
import { AlertExplorerPage } from "../features/alerts/AlertExplorerPage";
import { AnalyticsDashboardPage } from "../features/analytics/AnalyticsDashboardPage";
import { AcceptInvitePage } from "../features/auth/AcceptInvitePage";
import { LoginPage } from "../features/auth/LoginPage";
import { PasswordResetPage } from "../features/auth/PasswordResetPage";
import { RegisterCompanyPage } from "../features/auth/RegisterCompanyPage";
import { VerifyEmailPage } from "../features/auth/VerifyEmailPage";
import { OverviewDashboardPage } from "../features/dashboard/OverviewDashboardPage";
import { FoundationStatusPage } from "../features/foundation/FoundationStatusPage";
import { IncidentQueuePage } from "../features/incidents/IncidentQueuePage";
import { IntegrationsPage } from "../features/integrations/IntegrationsPage";
import { CompanyOnboardingPage } from "../features/onboarding/CompanyOnboardingPage";
import { ServicesPage } from "../features/services/ServicesPage";
import { SettingsPage } from "../features/settings/SettingsPage";
import { AlertSimulatorPage } from "../features/simulator/AlertSimulatorPage";
import { UsersAccessPage } from "../features/users/UsersAccessPage";
import { useAuthStore } from "../stores/authStore";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 10_000,
      retry: 1,
      refetchOnWindowFocus: false,
      networkMode: "offlineFirst",
    },
  },
});

function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const { accessToken, isBootstrapped } = useAuthStore();
  if (!isBootstrapped) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 text-sm text-slate-400">
        Restoring secure session...
      </div>
    );
  }
  if (!accessToken) {
    return <Navigate to="/login" replace />;
  }
  return <>{children}</>;
}

export function App() {
  const markBootstrapped = useAuthStore((s) => s.markBootstrapped);

  useEffect(() => {
    void refreshAccessToken().finally(() => {
      markBootstrapped();
    });
  }, [markBootstrapped]);

  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/register" element={<RegisterCompanyPage />} />
          <Route path="/verify-email" element={<VerifyEmailPage />} />
          <Route path="/accept-invite" element={<AcceptInvitePage />} />
          <Route path="/forgot-password" element={<PasswordResetPage defaultMode="request" />} />
          <Route path="/reset-password" element={<PasswordResetPage defaultMode="confirm" />} />
          <Route
            path="/onboarding"
            element={
              <ProtectedRoute>
                <CompanyOnboardingPage />
              </ProtectedRoute>
            }
          />
          {/* Foundation health & DB connectivity verification page (Phase 2) */}
          <Route path="/foundation" element={<FoundationStatusPage />} />
          <Route
            path="/"
            element={
              <ProtectedRoute>
                <AppShell />
              </ProtectedRoute>
            }
          >
            <Route index element={<Navigate to="/dashboard" replace />} />
            <Route path="dashboard" element={<OverviewDashboardPage />} />
            <Route path="alerts" element={<AlertExplorerPage />} />
            <Route path="incidents" element={<IncidentQueuePage />} />
            <Route path="incidents/:id" element={<IncidentQueuePage />} />
            <Route path="analytics" element={<AnalyticsDashboardPage />} />
            <Route path="services" element={<ServicesPage />} />
            <Route path="simulator" element={<AlertSimulatorPage />} />
            <Route path="integrations" element={<IntegrationsPage />} />
            <Route path="settings" element={<SettingsPage />} />
            <Route path="users" element={<UsersAccessPage />} />
          </Route>
          <Route path="*" element={<Navigate to="/dashboard" replace />} />
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
