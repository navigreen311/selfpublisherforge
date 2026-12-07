import React from "react";
import { render, screen, waitFor, fireEvent, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mockGet = jest.fn();
const mockPut = jest.fn();
const mockPost = jest.fn();
const mockDelete = jest.fn();
jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    put: (...args: unknown[]) => mockPut(...args),
    post: (...args: unknown[]) => mockPost(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
  },
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));

import { toast } from "sonner";
import { useAuthStore } from "@/lib/store";
import IntegrationsPage from "../page";

const D2D = {
  id: "d2d",
  name: "Draft2Digital",
  category: "distribution",
  description: "Wide ebook distribution.",
  docs_url: "https://www.draft2digital.com/",
  scope: "organization",
  configured: false,
  connected: false,
  hint: null,
  test_supported: true,
  fields: [{ name: "api_key", label: "API key", secret: true }],
};
const STRIPE = {
  id: "stripe",
  name: "Stripe",
  category: "payments",
  description: "Payments.",
  docs_url: "https://stripe.com/docs",
  scope: "platform",
  configured: true,
};

function status(d2d: Record<string, unknown> = {}) {
  return { data: { integrations: [STRIPE, { ...D2D, ...d2d }] } };
}

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <IntegrationsPage />
    </QueryClientProvider>
  );
}

function asRole(role: string) {
  useAuthStore.setState({ isAuthenticated: true, user: { id: "u", role } as never });
}

describe("IntegrationsPage", () => {
  beforeEach(() => {
    [mockGet, mockPut, mockPost, mockDelete].forEach((m) => m.mockReset());
    mockGet.mockImplementation((url: string) =>
      url.endsWith("/status") ? Promise.resolve(status()) : Promise.resolve({ data: { pinned: false, favorite: null } })
    );
    asRole("owner");
  });

  it("shows platform services read-only and org connections separately", async () => {
    renderPage();
    expect(await screen.findByText("Stripe")).toBeInTheDocument();
    expect(screen.getByText("Configured")).toBeInTheDocument();
    const card = screen.getByTestId("integration-d2d");
    expect(within(card).getByText("Not connected")).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "Connect" })).toBeInTheDocument();
  });

  it("connects with a password field and never renders the secret afterwards", async () => {
    mockPut.mockResolvedValue({ data: {} });
    renderPage();
    const card = await screen.findByTestId("integration-d2d");
    fireEvent.click(within(card).getByRole("button", { name: "Connect" }));
    const input = within(card).getByLabelText("API key");
    expect(input).toHaveAttribute("type", "password");
    fireEvent.change(input, { target: { value: "secret-d2d-key-1234" } });

    mockGet.mockImplementation((url: string) =>
      url.endsWith("/status")
        ? Promise.resolve(status({ connected: true, configured: true, hint: "1234" }))
        : Promise.resolve({ data: { pinned: false, favorite: null } })
    );
    fireEvent.click(within(card).getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(mockPut).toHaveBeenCalledWith("/api/v1/settings/integrations/d2d", {
        credentials: { api_key: "secret-d2d-key-1234" },
      })
    );
    expect(await screen.findByText("Key ending in 1234")).toBeInTheDocument();
    expect(screen.queryByDisplayValue("secret-d2d-key-1234")).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain("secret-d2d-key-1234");
  });

  it("tests and disconnects a connected integration", async () => {
    mockGet.mockImplementation((url: string) =>
      url.endsWith("/status")
        ? Promise.resolve(status({ connected: true, configured: true, hint: "1234" }))
        : Promise.resolve({ data: { pinned: false, favorite: null } })
    );
    mockPost.mockResolvedValue({ data: { ok: true, message: "Connected: Draft2Digital returned 2 book(s)." } });
    mockDelete.mockResolvedValue({});
    const confirmSpy = jest.spyOn(window, "confirm").mockReturnValue(true);
    renderPage();
    const card = await screen.findByTestId("integration-d2d");

    fireEvent.click(within(card).getByRole("button", { name: "Test connection" }));
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/api/v1/settings/integrations/d2d/test"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Connected: Draft2Digital returned 2 book(s)."));

    fireEvent.click(within(card).getByRole("button", { name: "Disconnect" }));
    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith("/api/v1/settings/integrations/d2d"));
    confirmSpy.mockRestore();
  });

  it("hides management controls from non-admins", async () => {
    asRole("editor");
    renderPage();
    const card = await screen.findByTestId("integration-d2d");
    expect(within(card).queryByRole("button", { name: "Connect" })).not.toBeInTheDocument();
    expect(screen.getByText("Only owners and admins can connect or disconnect.")).toBeInTheDocument();
  });
});
