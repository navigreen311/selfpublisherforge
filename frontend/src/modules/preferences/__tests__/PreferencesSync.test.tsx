import React from "react";
import { render, waitFor, act } from "@testing-library/react";

const mockGet = jest.fn();
const mockPatch = jest.fn();
jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    patch: (...args: unknown[]) => mockPatch(...args),
  },
}));
const mockReplace = jest.fn();
let mockPath = "/settings/preferences";
jest.mock("next/navigation", () => ({
  useRouter: () => ({ replace: mockReplace, push: jest.fn() }),
  usePathname: () => mockPath,
}));

import { useAuthStore, useUIStore } from "@/lib/store";
import { PreferencesSync, LANDING_DONE_KEY } from "../components/PreferencesSync";

function login() {
  useAuthStore.setState({
    isAuthenticated: true,
    user: { id: "u-1", email: "a@b.c", name: "A" } as never,
  });
}

function prefs(over: Record<string, unknown> = {}) {
  return {
    data: {
      theme: "dark",
      language: "en",
      default_landing_page: "/dashboard",
      date_format: "MMM d, yyyy",
      updated_at: "2026-12-01T00:00:00Z",
      ...over,
    },
  };
}

describe("PreferencesSync", () => {
  beforeEach(() => {
    mockGet.mockReset();
    mockPatch.mockReset().mockResolvedValue({ data: {} });
    mockReplace.mockReset();
    mockPath = "/settings/preferences";
    window.sessionStorage.clear();
    useAuthStore.setState({ isAuthenticated: false, user: null });
    useUIStore.setState({ theme: "light" });
  });

  it("applies the theme saved on the profile at login (server wins over localStorage)", async () => {
    mockGet.mockResolvedValue(prefs({ theme: "dark" }));
    login();
    render(<PreferencesSync />);
    await waitFor(() => expect(useUIStore.getState().theme).toBe("dark"));
    expect(mockGet).toHaveBeenCalledWith("/api/v1/preferences");
    expect(mockPatch).not.toHaveBeenCalled();
  });

  it("uploads the cached local theme when the profile has never been saved", async () => {
    mockGet.mockResolvedValue(prefs({ theme: "system", updated_at: null }));
    login();
    render(<PreferencesSync />);
    await waitFor(() => expect(mockPatch).toHaveBeenCalledWith("/api/v1/preferences", { theme: "light" }));
    expect(useUIStore.getState().theme).toBe("light");
  });

  it("saves later theme changes (e.g. the header toggle) to the profile", async () => {
    mockGet.mockResolvedValue(prefs({ theme: "light" }));
    login();
    render(<PreferencesSync />);
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    await act(async () => {
      await Promise.resolve();
    });
    act(() => useUIStore.getState().setTheme("dark"));
    await waitFor(() => expect(mockPatch).toHaveBeenCalledWith("/api/v1/preferences", { theme: "dark" }));
  });

  it("does nothing while logged out", () => {
    render(<PreferencesSync />);
    expect(mockGet).not.toHaveBeenCalled();
  });

  it("sends the user to their default landing page once per login", async () => {
    mockPath = "/dashboard";
    mockGet.mockResolvedValue(prefs({ default_landing_page: "/projects" }));
    login();
    render(<PreferencesSync />);
    await waitFor(() => expect(mockReplace).toHaveBeenCalledWith("/projects"));
    expect(window.sessionStorage.getItem(LANDING_DONE_KEY)).toBe("u-1");
  });
});
