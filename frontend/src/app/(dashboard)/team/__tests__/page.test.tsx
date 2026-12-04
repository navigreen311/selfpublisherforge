import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPatch = jest.fn();
const mockDelete = jest.fn();

jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    patch: (...args: unknown[]) => mockPatch(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
  },
}));

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));

import { toast } from "sonner";
import TeamPage from "../page";

const mockToast = toast as unknown as { success: jest.Mock; error: jest.Mock; warning: jest.Mock };

const ME = "u-owner";

const members = (role: string, canManage: boolean) => ({
  members: [
    { id: ME, user_id: ME, email: "owner@example.com", name: "Olive Owner", role: "owner", joined_at: "2026-01-01T00:00:00Z" },
    { id: "u-admin", user_id: "u-admin", email: "admin@example.com", name: "Ada Admin", role: "admin", joined_at: "2026-01-02T00:00:00Z" },
    { id: "u-writer", user_id: "u-writer", email: "writer@example.com", name: "Wes Writer", role: "writer", joined_at: "2026-01-03T00:00:00Z" },
  ],
  total: 3,
  current_user_id: role === "owner" ? ME : role === "admin" ? "u-admin" : "u-writer",
  current_role: role,
  can_manage: canManage,
});

const invitations = {
  invitations: [
    {
      id: "inv-1",
      email: "pending@example.com",
      role: "editor",
      status: "pending",
      invited_at: "2026-12-01T00:00:00Z",
      expires_at: "2026-12-08T00:00:00Z",
      invited_by: ME,
      last_sent_at: "2026-12-01T00:00:00Z",
      send_count: 1,
      email_sent: null,
    },
  ],
  total: 1,
};

function routeGets(role: string, canManage: boolean) {
  mockGet.mockImplementation((url: string) => {
    if (url === "/api/v1/team/members") return Promise.resolve({ data: members(role, canManage) });
    if (url === "/api/v1/team/invitations") return Promise.resolve({ data: invitations });
    return Promise.reject(new Error(`unexpected GET ${url}`));
  });
}

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <TeamPage />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe("Team page", () => {
  it("lists members with their roles from the team API", async () => {
    routeGets("owner", true);
    renderPage();
    expect(await screen.findByText("Ada Admin")).toBeInTheDocument();
    expect(screen.getByText("Wes Writer")).toBeInTheDocument();
    expect(screen.getByText("(you)")).toBeInTheDocument();
    expect(screen.getByLabelText("Role for Wes Writer")).toHaveValue("writer");
    expect(mockGet).toHaveBeenCalledWith("/api/v1/team/members");
  });

  it("an owner invites someone with a role", async () => {
    routeGets("owner", true);
    mockPost.mockResolvedValue({ data: { ...invitations.invitations[0], email: "new@example.com", email_sent: true } });
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Email address"), "new@example.com");
    await user.selectOptions(screen.getByLabelText("Role"), "editor");
    await user.click(screen.getByRole("button", { name: "Send invitation" }));
    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith("/api/v1/team/invitations", { email: "new@example.com", role: "editor" })
    );
    expect(mockToast.success).toHaveBeenCalledWith("Invitation sent to new@example.com");
  });

  it("says so when the invitation was saved but not emailed", async () => {
    routeGets("owner", true);
    mockPost.mockResolvedValue({ data: { ...invitations.invitations[0], email_sent: false } });
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Email address"), "x@example.com");
    await user.click(screen.getByRole("button", { name: "Send invitation" }));
    await waitFor(() => expect(mockToast.warning).toHaveBeenCalled());
  });

  it("shows pending invitations and resends / revokes them", async () => {
    routeGets("owner", true);
    mockPost.mockResolvedValue({ data: invitations.invitations[0] });
    mockDelete.mockResolvedValue({ data: { ...invitations.invitations[0], status: "revoked" } });
    renderPage();
    const user = userEvent.setup();
    expect(await screen.findByText("pending@example.com")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Resend" }));
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/api/v1/team/invitations/inv-1/resend"));
    await user.click(screen.getByRole("button", { name: "Revoke" }));
    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith("/api/v1/team/invitations/inv-1"));
  });

  it("changes a role and removes a member after confirmation", async () => {
    routeGets("owner", true);
    mockPatch.mockResolvedValue({ data: {} });
    mockDelete.mockResolvedValue({ data: { sessions_revoked: 1 } });
    renderPage();
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText("Role for Wes Writer"), "viewer");
    await waitFor(() =>
      expect(mockPatch).toHaveBeenCalledWith("/api/v1/team/members/u-writer", { role: "viewer" })
    );

    const row = screen.getByText("Wes Writer").closest("tr") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Remove" }));
    expect(within(row).getByText("Remove Wes Writer? They lose access immediately.")).toBeInTheDocument();
    expect(mockDelete).not.toHaveBeenCalled();
    await user.click(within(row).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith("/api/v1/team/members/u-writer"));
  });

  it("an admin cannot act on an owner or grant the owner role", async () => {
    routeGets("admin", true);
    renderPage();
    const ownerRow = (await screen.findByText("Olive Owner")).closest("tr") as HTMLElement;
    expect(within(ownerRow).queryByRole("combobox")).not.toBeInTheDocument();
    expect(within(ownerRow).queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
    const options = within(screen.getByLabelText("Role for Wes Writer")).getAllByRole("option");
    expect(options.map((o) => (o as HTMLOptionElement).value)).not.toContain("owner");
  });

  it("a writer sees the team read-only and never fetches invitations", async () => {
    routeGets("writer", false);
    renderPage();
    expect(await screen.findByText("Olive Owner")).toBeInTheDocument();
    expect(screen.getByText("Only owners and admins can invite people or change roles.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Email address")).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
    expect(mockGet).not.toHaveBeenCalledWith("/api/v1/team/invitations");
  });

  it("shows the backend's message when an action is refused", async () => {
    routeGets("owner", true);
    mockPatch.mockRejectedValue({
      response: { status: 409, data: { error: { code: "LAST_OWNER", message: "An organization must keep at least one owner" } } },
    });
    renderPage();
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText("Role for Ada Admin"), "editor");
    await waitFor(() =>
      expect(mockToast.error).toHaveBeenCalledWith("An organization must keep at least one owner")
    );
  });
});
