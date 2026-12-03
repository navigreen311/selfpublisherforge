"use client";

/**
 * Makes the `team` namespace available to the team pages.
 *
 * The app-wide client provider (src/components/providers.tsx, a shared file
 * P-04 may not edit) imports a fixed list of namespace files, and the platform
 * sprint's new namespaces -- `team` among them -- are not on it, so
 * useTranslations("team") rendered raw key paths. Until that list gains
 * `team` (escalated), this provider merges the namespace in for the subtree
 * it wraps. Once the app provider carries `team`, it passes children through
 * untouched.
 */

import type { ReactNode } from "react";
import {
  NextIntlClientProvider,
  useLocale,
  useMessages,
  useTimeZone,
  type AbstractIntlMessages,
} from "next-intl";
import teamMessages from "@/messages/en/team.json";

export function TeamIntlProvider({ children }: { children: ReactNode }) {
  const locale = useLocale();
  const timeZone = useTimeZone();
  const messages = useMessages() as AbstractIntlMessages;
  const existing = messages?.team as Record<string, unknown> | undefined;
  if (existing && Object.keys(existing).length > 0) return <>{children}</>;
  return (
    <NextIntlClientProvider
      locale={locale}
      timeZone={timeZone}
      messages={{ ...messages, team: teamMessages } as AbstractIntlMessages}
    >
      {children}
    </NextIntlClientProvider>
  );
}
