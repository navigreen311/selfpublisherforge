/**
 * P-24B: the saved interface language is applied. PreferencesSync copies it
 * into the UI store on login, the dashboard layout mounts PreferencesSync, and
 * providers.tsx loads that locale's messages over the English ones.
 */
import React from "react";
import { render, waitFor } from "@testing-library/react";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({
  api: { get: (...a: unknown[]) => mockGet(...a), patch: jest.fn().mockResolvedValue({ data: {} }) },
}));
jest.mock("next/navigation", () => ({
  useRouter: () => ({ replace: jest.fn(), push: jest.fn() }),
  usePathname: () => "/projects",
}));

import { useAuthStore, useUIStore } from "@/lib/store";
import { PreferencesSync } from "../components/PreferencesSync";
import { loadLocaleMessages } from "@/lib/locale-messages";
import enBase from "@/messages/en.json";

function prefs(language: string) {
  return {
    data: { theme: "light", language, default_landing_page: "/dashboard", date_format: "MMM d, yyyy", updated_at: "2026-12-01T00:00:00Z" },
  };
}

describe("saved locale", () => {
  beforeEach(() => {
    mockGet.mockReset();
    window.sessionStorage.clear();
    useUIStore.setState({ theme: "light", locale: "en" });
    useAuthStore.setState({ isAuthenticated: false, user: null });
  });

  it("PreferencesSync applies the language saved on the profile", async () => {
    mockGet.mockResolvedValue(prefs("de"));
    useAuthStore.setState({ isAuthenticated: true, user: { id: "u-9" } as never });
    render(<PreferencesSync />);
    await waitFor(() => expect(useUIStore.getState().locale).toBe("de"));
  });

  it("ignores a language the interface does not support", async () => {
    mockGet.mockResolvedValue(prefs("fr"));
    useAuthStore.setState({ isAuthenticated: true, user: { id: "u-10" } as never });
    render(<PreferencesSync />);
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    expect(useUIStore.getState().locale).toBe("en");
  });

  it("loads Spanish messages over English (translated where present, English fallback)", async () => {
    const en = enBase as Record<string, any>;
    const es = (await loadLocaleMessages("es", en)) as Record<string, any>;
    expect(es.common.save).not.toBe(en.common.save);
    expect(typeof es.preferences.heading).toBe("string");
    expect(es.preferences.heading).not.toBe("Preferences");
  });

  it("returns the English messages unchanged for en", async () => {
    const en = enBase as Record<string, unknown>;
    await expect(loadLocaleMessages("en", en)).resolves.toBe(en);
  });
});

