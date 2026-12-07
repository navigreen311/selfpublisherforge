"use client";

import { useEffect, useRef } from "react";
import { usePathname, useRouter } from "next/navigation";
import { api } from "@/lib/api";
import { useAuthStore, useUIStore } from "@/lib/store";
import { isValidLocale } from "@/i18n/config";
import { PREFERENCES_URL, type Preferences, type Theme } from "../hooks";

/** sessionStorage flag: the landing-page redirect already ran for this login. */
export const LANDING_DONE_KEY = "spf_landing_redirect_done";

function sessionFlag(get: boolean, value?: string): string | null {
  try {
    if (get) return window.sessionStorage.getItem(LANDING_DONE_KEY);
    window.sessionStorage.setItem(LANDING_DONE_KEY, value ?? "1");
  } catch {
    // Storage unavailable (private mode): the redirect simply may run again.
  }
  return null;
}

/**
 * Keeps the theme in the user's profile and the browser in step.
 *
 * - On login (first render with an authenticated user), the server's saved
 *   theme wins and is written into the UI store, which persists it to
 *   localStorage as a cache. If the user never saved preferences on the server
 *   but has a non-default local theme, that local choice is uploaded once.
 * - Afterwards, any theme change made anywhere (the header toggle, the
 *   preferences tab) is saved to the server.
 * - The saved interface language is applied (providers.tsx loads its messages).
 * - Once per login, a visit to /dashboard is redirected to the user's default
 *   landing page.
 *
 * Renders nothing. Mounted once in the dashboard layout (P-24B).
 */
export function PreferencesSync() {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const userId = useAuthStore((s) => s.user?.id ?? null);
  const theme = useUIStore((s) => s.theme);
  const setTheme = useUIStore((s) => s.setTheme);
  const router = useRouter();
  const pathname = usePathname();

  // The theme the server is known to hold; null until the first sync is done.
  const serverTheme = useRef<Theme | null>(null);
  const syncedFor = useRef<string | null>(null);

  useEffect(() => {
    if (!isAuthenticated) {
      serverTheme.current = null;
      syncedFor.current = null;
      return;
    }
    const who = userId ?? "me";
    if (syncedFor.current === who) return;
    syncedFor.current = who;

    let cancelled = false;
    (async () => {
      try {
        const { data } = await api.get<Preferences>(PREFERENCES_URL);
        if (cancelled) return;
        const local = useUIStore.getState().theme;
        if (data.updated_at === null && local !== data.theme) {
          // Never saved server-side: adopt the browser's existing choice.
          await api.patch(PREFERENCES_URL, { theme: local });
          serverTheme.current = local;
        } else {
          serverTheme.current = data.theme;
          if (local !== data.theme) setTheme(data.theme);
        }
        // The saved interface language follows the user to every device.
        if (typeof data.language === "string" && isValidLocale(data.language)) {
          const ui = useUIStore.getState();
          if (typeof ui.setLocale === "function" && ui.locale !== data.language) ui.setLocale(data.language);
        }

        if (
          sessionFlag(true) !== who &&
          pathname === "/dashboard" &&
          data.default_landing_page &&
          data.default_landing_page !== "/dashboard"
        ) {
          router.replace(data.default_landing_page);
        }
        sessionFlag(false, who);
      } catch {
        // Offline or not allowed: keep the cached local theme; retry next login.
        syncedFor.current = null;
      }
    })();
    return () => {
      cancelled = true;
    };
    // Only re-run when the logged-in identity changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAuthenticated, userId]);

  useEffect(() => {
    if (!isAuthenticated || serverTheme.current === null) return;
    if (theme === serverTheme.current) return;
    const next = theme;
    serverTheme.current = next;
    api.patch(PREFERENCES_URL, { theme: next }).catch(() => {
      // Leave the local choice in place; the next login reconciles.
    });
  }, [theme, isAuthenticated]);

  return null;
}
