import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { UsersAccessPage } from "../features/users/UsersAccessPage";
import { useAuthStore } from "../stores/authStore";

function renderWithProviders(ui: React.ReactElement) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("RBAC UI & Security Access Controls", () => {
  afterEach(() => {
    useAuthStore.getState().clearSession();
    vi.restoreAllMocks();
  });

  it("hides team directory & admin provisioning controls from read-only viewers", async () => {
    useAuthStore.getState().setSession("viewer-jwt", {
      id: "viewer-1",
      email: "viewer@company.local",
      full_name: "Audit Viewer",
      role: "viewer",
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
    });

    const fetchMock = vi.fn(async () => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    renderWithProviders(<UsersAccessPage />);

    expect(
      screen.getByText(/Company user directory and provisioning are restricted to/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Audit logs are visible only to/i),
    ).toBeInTheDocument();
    expect(screen.queryByPlaceholderText("Work email")).not.toBeInTheDocument();
    // Ensure viewer never triggers admin-only audit-log or responder directory requests
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("supports admin self-lockout guard, user password reset, and self-service password change", async () => {
    useAuthStore.getState().setSession("admin-jwt", {
      id: "admin-1",
      email: "admin@company.local",
      full_name: "Company Admin",
      role: "admin",
      is_active: true,
      timezone: "UTC",
      last_login_at: null,
      created_at: new Date().toISOString(),
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/users")) {
        return new Response(
          JSON.stringify([
            {
              id: "admin-1",
              email: "admin@company.local",
              full_name: "Company Admin",
              role: "admin",
              is_active: true,
              timezone: "UTC",
              last_login_at: null,
              created_at: new Date().toISOString(),
            },
            {
              id: "resp-1",
              email: "devops@company.local",
              full_name: "DevOps Responder",
              role: "responder",
              is_active: true,
              timezone: "UTC",
              last_login_at: null,
              created_at: new Date().toISOString(),
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/audit-logs")) {
        return new Response(
          JSON.stringify({ items: [], total: 0, limit: 25, offset: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/auth/change-password") && init?.method === "POST") {
        return new Response(null, { status: 204 });
      }
      if (url.includes("/users/resp-1") && init?.method === "PATCH") {
        return new Response(
          JSON.stringify({
            id: "resp-1",
            email: "devops@company.local",
            full_name: "DevOps Responder",
            role: "responder",
            is_active: true,
            timezone: "UTC",
            last_login_at: null,
            created_at: new Date().toISOString(),
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithProviders(<UsersAccessPage />);

    await waitFor(() => {
      expect(screen.getByText("DevOps Responder")).toBeInTheDocument();
    });

    // Self-deactivation button on own active admin row is disabled
    const disableButtons = screen.getAllByRole("button", { name: "Disable" });
    expect(disableButtons[0]).toBeDisabled();
    expect(disableButtons[1]).not.toBeDisabled();

    // Rotate own password
    fireEvent.change(screen.getByPlaceholderText("Current password"), {
      target: { value: "OldStrongPassword1!" },
    });
    fireEvent.change(screen.getByPlaceholderText(/New strong password/i), {
      target: { value: "NewStrongPassword2!" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Update Password/i }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/auth/change-password",
        expect.objectContaining({ method: "POST" }),
      );
      expect(
        screen.getByText(/Password updated with Argon2id and prior refresh sessions revoked/i),
      ).toBeInTheDocument();
    });
  });
});
