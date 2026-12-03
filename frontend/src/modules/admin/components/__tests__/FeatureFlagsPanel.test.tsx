import React from "react";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { NextIntlClientProvider } from "next-intl";
import adminMessages from "@/messages/en/admin.json";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPut = jest.fn();
const mockDelete = jest.fn();

jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    put: (...args: unknown[]) => mockPut(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
  },
}));

import { FeatureFlagsPanel } from "../FeatureFlagsPanel";

const ORG_B = "4b9f2c1e-0000-4000-8000-00000000000b";

function renderPanel() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <NextIntlClientProvider locale="en" messages={{ admin: adminMessages }}>
      <QueryClientProvider client={qc}>
        <FeatureFlagsPanel />
      </QueryClientProvider>
    </NextIntlClientProvider>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockGet.mockImplementation((url: string) => {
    if (url === "/api/v1/admin/feature-flags") {
      return Promise.resolve({
        data: {
          flags: [
            { key: "ai-generation", enabled: true, description: "AI", overrides: {}, persisted: false },
            { key: "beta-export", enabled: false, description: null, overrides: { [ORG_B]: true }, persisted: true },
          ],
        },
      });
    }
    if (url === "/api/v1/admin/organizations") {
      return Promise.resolve({ data: [{ id: ORG_B, name: "Org B" }] });
    }
    return Promise.reject(new Error(`unexpected GET ${url}`));
  });
  mockPut.mockResolvedValue({ data: {} });
  mockPost.mockResolvedValue({ data: {} });
  mockDelete.mockResolvedValue({ data: {} });
});

describe("FeatureFlagsPanel", () => {
  it("lists stored and built-in flags from the API", async () => {
    renderPanel();
    expect(await screen.findByTestId("flag-ai-generation")).toBeInTheDocument();
    expect(screen.getByTestId("flag-beta-export")).toBeInTheDocument();
    expect(screen.getByText("Built-in default — not saved yet.")).toBeInTheDocument();
    expect(screen.getByText("Overrides (1)")).toBeInTheDocument();
    // A built-in (unsaved) flag cannot be deleted; a stored one can.
    expect(within(screen.getByTestId("flag-ai-generation")).queryByText("Delete")).not.toBeInTheDocument();
    expect(within(screen.getByTestId("flag-beta-export")).getByText("Delete")).toBeInTheDocument();
  });

  it("toggles a flag's global value with PUT", async () => {
    renderPanel();
    fireEvent.click(await screen.findByRole("switch", { name: "Toggle beta-export" }));
    await waitFor(() =>
      expect(mockPut).toHaveBeenCalledWith("/api/v1/admin/feature-flags/beta-export", { enabled: true })
    );
  });

  it("shows overrides by organization name and clears one", async () => {
    renderPanel();
    fireEvent.click(await screen.findByText("Overrides (1)"));
    expect(await screen.findByText(/Org B:/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("Clear"));
    await waitFor(() =>
      expect(mockDelete).toHaveBeenCalledWith(`/api/v1/admin/feature-flags/beta-export/orgs/${ORG_B}`)
    );
  });

  it("sets a per-organization override", async () => {
    renderPanel();
    fireEvent.click(await screen.findByText("Overrides (0)"));
    await screen.findByRole("option", { name: "Org B" });
    fireEvent.change(screen.getByLabelText("Organization"), { target: { value: ORG_B } });
    fireEvent.click(screen.getByText("Force off"));
    await waitFor(() =>
      expect(mockPut).toHaveBeenCalledWith(`/api/v1/admin/feature-flags/ai-generation/orgs/${ORG_B}`, {
        enabled: false,
      })
    );
  });

  it("creates a flag and refuses an invalid key", async () => {
    renderPanel();
    await screen.findByTestId("flag-ai-generation");
    const key = screen.getByLabelText("new-flag-key");
    fireEvent.change(key, { target: { value: "Bad Key!" } });
    expect(screen.getByText("Create flag")).toBeDisabled();
    fireEvent.change(key, { target: { value: "new-editor" } });
    fireEvent.change(screen.getByLabelText("Description (optional)"), { target: { value: "Beta editor" } });
    fireEvent.click(screen.getByText("Create flag"));
    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith("/api/v1/admin/feature-flags", {
        key: "new-editor",
        enabled: false,
        description: "Beta editor",
      })
    );
  });

  it("deletes a stored flag", async () => {
    renderPanel();
    fireEvent.click(within(await screen.findByTestId("flag-beta-export")).getByText("Delete"));
    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith("/api/v1/admin/feature-flags/beta-export"));
  });
});
