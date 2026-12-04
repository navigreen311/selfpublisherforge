import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";

const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({
  api: { post: (...args: unknown[]) => mockPost(...args) },
}));

const mockPush = jest.fn();
jest.mock("next/navigation", () => ({ useRouter: () => ({ push: mockPush }) }));

jest.mock("next/link", () => {
  return function MockLink({ children, href }: { children: React.ReactNode; href: string }) {
    return <a href={href}>{children}</a>;
  };
});

const mockStore = {
  isAuthenticated: false,
  setTokens: jest.fn(),
  setUser: jest.fn(),
  logout: jest.fn(),
};
jest.mock("@/lib/store", () => ({ useAuthStore: () => mockStore }));

import AcceptInvitationPage from "../page";

const preview = (accountExists: boolean) => ({
  org_name: "Acme Press",
  email: "new@example.com",
  role: "writer",
  expires_at: "2026-12-10T00:00:00Z",
  account_exists: accountExists,
});

beforeEach(() => {
  jest.clearAllMocks();
  mockStore.isAuthenticated = false;
  window.location.hash = "#token=tok_abcdefghijklmnop";
});

describe("Accept invitation page", () => {
  it("posts the token from the URL fragment, never a query string", async () => {
    mockPost.mockResolvedValueOnce({ data: preview(false) });
    render(<AcceptInvitationPage />);
    expect(await screen.findByText("Join Acme Press")).toBeInTheDocument();
    expect(mockPost).toHaveBeenCalledWith("/api/v1/team/invitations/preview", { token: "tok_abcdefghijklmnop" });
    expect(screen.getByText("You have been invited to join Acme Press as Writer.")).toBeInTheDocument();
  });

  it("a new person creates an account and lands on the dashboard", async () => {
    mockPost.mockResolvedValueOnce({ data: preview(false) }).mockResolvedValueOnce({
      data: {
        user: { id: "u1", email: "new@example.com", name: "New", org_id: "o1", role: "writer" },
        tokens: { access_token: "acc", refresh_token: "ref", token_type: "bearer", expires_in: 900 },
      },
    });
    render(<AcceptInvitationPage />);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Your name"), "New Person");
    await user.type(screen.getByLabelText("Choose a password"), "Str0ng!Passw0rd");
    await user.click(screen.getByRole("button", { name: "Create account and join" }));
    await waitFor(() =>
      expect(mockPost).toHaveBeenLastCalledWith("/api/v1/team/invitations/accept-new", {
        token: "tok_abcdefghijklmnop",
        name: "New Person",
        password: "Str0ng!Passw0rd",
      })
    );
    expect(mockStore.setTokens).toHaveBeenCalledWith("acc", "ref");
    expect(mockPush).toHaveBeenCalledWith("/dashboard");
  });

  it("a signed-in user accepts, is signed out, and is told to sign in again", async () => {
    mockStore.isAuthenticated = true;
    mockPost
      .mockResolvedValueOnce({ data: preview(true) })
      .mockResolvedValueOnce({ data: { org_id: "o1", role: "writer", reauth_required: true } });
    render(<AcceptInvitationPage />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Accept invitation" }));
    await waitFor(() =>
      expect(mockPost).toHaveBeenLastCalledWith("/api/v1/team/invitations/accept", { token: "tok_abcdefghijklmnop" })
    );
    expect(mockStore.logout).toHaveBeenCalled();
    expect(await screen.findByText("You have joined. Sign in again to continue.")).toBeInTheDocument();
  });

  it("an existing account that is signed out is sent to sign in", async () => {
    mockPost.mockResolvedValueOnce({ data: preview(true) });
    render(<AcceptInvitationPage />);
    expect(
      await screen.findByText("An account already exists for new@example.com. Sign in with it, then open this link again.")
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login");
  });

  it("an expired invitation says so", async () => {
    mockPost.mockRejectedValueOnce({ response: { status: 410 } });
    render(<AcceptInvitationPage />);
    expect(await screen.findByText("This invitation has expired. Ask for a new one.")).toBeInTheDocument();
  });

  it("a revoked or unknown invitation says so", async () => {
    mockPost.mockRejectedValueOnce({ response: { status: 404 } });
    render(<AcceptInvitationPage />);
    expect(await screen.findByText("This invitation is no longer valid. Ask for a new one.")).toBeInTheDocument();
  });

  it("a link without a token makes no request", async () => {
    window.location.hash = "";
    render(<AcceptInvitationPage />);
    expect(
      await screen.findByText("This invitation link is incomplete. Open the link from your email again.")
    ).toBeInTheDocument();
    expect(mockPost).not.toHaveBeenCalled();
  });
});
