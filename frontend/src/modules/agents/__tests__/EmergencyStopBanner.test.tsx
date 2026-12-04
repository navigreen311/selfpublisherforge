/**
 * P-02 (T-011): the agents page shows the emergency-stop state and lets an
 * owner/admin resume. Talks to the real hooks; only the API client is mocked.
 */
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mockGet = jest.fn();
const mockPost = jest.fn();

jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    patch: jest.fn(),
    delete: jest.fn(),
  },
}));

import { useAuthStore } from "@/lib/store";
import { EmergencyStopBanner } from "../components/EmergencyStopBanner";

const STOPPED = {
  emergency_stop_active: true,
  stopped_at: "2026-12-03T10:00:00Z",
  resumed_at: null,
};

function renderBanner() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <EmergencyStopBanner />
    </QueryClientProvider>
  );
}

function signInAs(role: string) {
  useAuthStore.setState({
    user: {
      id: "u1",
      email: "u@example.com",
      name: "U",
      avatar_url: null,
      role,
      org_id: "o1",
      is_active: true,
      last_login_at: null,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    } as never,
    isAuthenticated: true,
  });
}

describe("EmergencyStopBanner", () => {
  beforeEach(() => {
    mockGet.mockReset();
    mockPost.mockReset();
    useAuthStore.setState({ user: null, isAuthenticated: false });
  });

  it("renders nothing while the emergency stop is off", async () => {
    mockGet.mockResolvedValue({ data: { emergency_stop_active: false, stopped_at: null, resumed_at: null } });
    renderBanner();
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith("/api/v1/agents/emergency-stop"));
    expect(screen.queryByTestId("emergency-stop-banner")).not.toBeInTheDocument();
  });

  it("shows the stop and lets an owner resume", async () => {
    signInAs("owner");
    mockGet.mockResolvedValueOnce({ data: STOPPED });
    mockGet.mockResolvedValue({ data: { ...STOPPED, emergency_stop_active: false } });
    mockPost.mockResolvedValue({
      data: { emergency_stop_active: false, stopped_at: STOPPED.stopped_at, resumed_at: "2026-12-03T11:00:00Z" },
    });
    renderBanner();

    const banner = await screen.findByTestId("emergency-stop-banner");
    expect(banner).toHaveAttribute("role", "alert");
    expect(screen.getByText("Agents are stopped")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /turn off the emergency stop/i }));

    expect(mockPost).toHaveBeenCalledWith("/api/v1/agents/emergency-stop/resume");
    await waitFor(() => expect(screen.queryByTestId("emergency-stop-banner")).not.toBeInTheDocument());
  });

  it("shows no resume button to a writer", async () => {
    signInAs("writer");
    mockGet.mockResolvedValue({ data: STOPPED });
    renderBanner();

    await screen.findByTestId("emergency-stop-banner");
    expect(screen.queryByRole("button", { name: /turn off the emergency stop/i })).not.toBeInTheDocument();
    expect(screen.getByText("Only an owner or admin can resume agents.")).toBeInTheDocument();
  });

  it("tells the admin when resuming fails", async () => {
    signInAs("admin");
    mockGet.mockResolvedValue({ data: STOPPED });
    mockPost.mockRejectedValue(new Error("403"));
    renderBanner();

    await userEvent.click(await screen.findByRole("button", { name: /turn off the emergency stop/i }));

    expect(await screen.findByText("Could not resume agents. Try again.")).toBeInTheDocument();
    expect(screen.getByTestId("emergency-stop-banner")).toBeInTheDocument();
  });
});
