import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mockGet = jest.fn();
const mockPatch = jest.fn();
jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    patch: (...args: unknown[]) => mockPatch(...args),
  },
}));
jest.mock("next/navigation", () => ({
  useRouter: () => ({ replace: jest.fn(), push: jest.fn() }),
  usePathname: () => "/settings/preferences",
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

import { useUIStore } from "@/lib/store";
import PreferencesSettingsPage from "../page";

const SAVED = {
  theme: "system",
  language: "en",
  default_landing_page: "/dashboard",
  date_format: "MMM d, yyyy",
  updated_at: "2026-12-01T00:00:00Z",
};

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <PreferencesSettingsPage />
    </QueryClientProvider>
  );
}

describe("PreferencesSettingsPage", () => {
  beforeEach(() => {
    mockGet.mockReset().mockResolvedValue({ data: SAVED });
    mockPatch.mockReset();
    useUIStore.setState({ theme: "system" });
  });

  it("loads the saved preferences from the profile", async () => {
    renderPage();
    expect(screen.getByRole("heading", { name: "Preferences" })).toBeInTheDocument();
    expect(await screen.findByRole("radio", { name: "System" })).toBeChecked();
    expect(screen.getByLabelText("Language")).toHaveValue("en");
    expect(screen.getByLabelText("Default landing page")).toHaveValue("/dashboard");
    expect(screen.getByLabelText("Date format")).toHaveValue("MMM d, yyyy");
  });

  it("saves every field and applies the theme", async () => {
    mockPatch.mockImplementation((_url: string, body: Record<string, unknown>) =>
      Promise.resolve({ data: { ...SAVED, ...body } })
    );
    renderPage();
    fireEvent.click(await screen.findByRole("radio", { name: "Dark" }));
    fireEvent.change(screen.getByLabelText("Language"), { target: { value: "de" } });
    fireEvent.change(screen.getByLabelText("Default landing page"), { target: { value: "/projects" } });
    fireEvent.change(screen.getByLabelText("Date format"), { target: { value: "yyyy-MM-dd" } });
    fireEvent.click(screen.getByRole("button", { name: "Save preferences" }));

    await waitFor(() =>
      expect(mockPatch).toHaveBeenCalledWith("/api/v1/preferences", {
        theme: "dark",
        language: "de",
        default_landing_page: "/projects",
        date_format: "yyyy-MM-dd",
      })
    );
    await waitFor(() => expect(useUIStore.getState().theme).toBe("dark"));
  });

  it("shows an error state when loading fails", async () => {
    mockGet.mockReset().mockRejectedValue(new Error("boom"));
    renderPage();
    expect(await screen.findByText("Could not load your preferences.")).toBeInTheDocument();
  });
});
