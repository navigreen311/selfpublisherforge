"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { NextIntlClientProvider, type AbstractIntlMessages } from "next-intl";
import { useEffect, useState } from "react";
import { Toaster } from "sonner";
import type { Locale } from "@/i18n/config";
import { loadLocaleMessages } from "@/lib/locale-messages";
import { useUIStore } from "@/lib/store";

// Base messages (flat structure)
import baseMessages from "@/messages/en.json";

// Namespace-specific messages (nested structure — override base)
import adminMessages from "@/messages/en/admin.json";
import advertisingMessages from "@/messages/en/advertising.json";
import agentsMessages from "@/messages/en/agents.json";
import analyticsMessages from "@/messages/en/analytics.json";
import authMessages from "@/messages/en/auth.json";
import dashboardMessages from "@/messages/en/dashboard.json";
import homeMessages from "@/messages/en/home.json";
import knowledgeMessages from "@/messages/en/knowledge.json";
import marketMessages from "@/messages/en/market.json";
import marketingMessages from "@/messages/en/marketing.json";
import pipelineMessages from "@/messages/en/pipeline.json";
import projectsMessages from "@/messages/en/projects.json";
import publishingMessages from "@/messages/en/publishing.json";
import settingsMessages from "@/messages/en/settings.json";
import writingMessages from "@/messages/en/writing.json";
import competitorsMessages from "@/messages/en/competitors.json";
import coverDesignMessages from "@/messages/en/cover-design.json";
import onboardingMessages from "@/messages/en/onboarding.json";
import pricingMessages from "@/messages/en/pricing.json";
import productPageMessages from "@/messages/en/product-page.json";
import reviewsMessages from "@/messages/en/reviews.json";
import styleProfilesMessages from "@/messages/en/style-profiles.json";
// Namespaces for modules added in the platform sprint (P-00 created the files).
import audiobookMessages from "@/messages/en/audiobook.json";
import bulkOpsMessages from "@/messages/en/bulk-ops.json";
import dictationMessages from "@/messages/en/dictation.json";
import favoritesMessages from "@/messages/en/favorites.json";
import forecastMessages from "@/messages/en/forecast.json";
import penNamesMessages from "@/messages/en/pen-names.json";
import preferencesMessages from "@/messages/en/preferences.json";
import privacyMessages from "@/messages/en/privacy.json";
import proofOrdersMessages from "@/messages/en/proof-orders.json";
import royaltiesMessages from "@/messages/en/royalties.json";
import seriesMessages from "@/messages/en/series.json";
import taxMessages from "@/messages/en/tax.json";
import teamMessages from "@/messages/en/team.json";
import webhooksMessages from "@/messages/en/webhooks.json";

// Deep-merge namespace files into the base messages so that
// useTranslations("dashboard") finds the correct nested keys.
const base = baseMessages as Record<string, unknown>;
const messages = {
  ...baseMessages,
  admin: adminMessages,
  advertising: { ...(base.advertising ?? {}), ...advertisingMessages },
  agents: { ...(base.agents ?? {}), ...agentsMessages },
  analytics: { ...(base.analytics ?? {}), ...analyticsMessages },
  auth: { ...(base.auth ?? {}), ...authMessages },
  competitors: competitorsMessages,
  "cover-design": coverDesignMessages,
  dashboard: dashboardMessages,
  home: homeMessages,
  knowledge: { ...(base.knowledge ?? {}), ...knowledgeMessages },
  market: { ...(base.market ?? {}), ...marketMessages },
  marketing: { ...(base.marketing ?? {}), ...marketingMessages },
  onboarding: onboardingMessages,
  pipeline: { ...(base.pipeline ?? {}), ...pipelineMessages },
  pricing: pricingMessages,
  "product-page": productPageMessages,
  projects: projectsMessages,
  publishing: { ...(base.publishing ?? {}), ...publishingMessages },
  reviews: reviewsMessages,
  settings: { ...(base.settings ?? {}), ...settingsMessages },
  "style-profiles": styleProfilesMessages,
  writing: { ...(base.writing ?? {}), ...writingMessages },
  "audiobook": { ...((base["audiobook"] as object) ?? {}), ...audiobookMessages },
  "bulk-ops": { ...((base["bulk-ops"] as object) ?? {}), ...bulkOpsMessages },
  "dictation": { ...((base["dictation"] as object) ?? {}), ...dictationMessages },
  "favorites": { ...((base["favorites"] as object) ?? {}), ...favoritesMessages },
  "forecast": { ...((base["forecast"] as object) ?? {}), ...forecastMessages },
  "pen-names": { ...((base["pen-names"] as object) ?? {}), ...penNamesMessages },
  "preferences": { ...((base["preferences"] as object) ?? {}), ...preferencesMessages },
  "privacy": { ...((base["privacy"] as object) ?? {}), ...privacyMessages },
  "proof-orders": { ...((base["proof-orders"] as object) ?? {}), ...proofOrdersMessages },
  "royalties": { ...((base["royalties"] as object) ?? {}), ...royaltiesMessages },
  "series": { ...((base["series"] as object) ?? {}), ...seriesMessages },
  "tax": { ...((base["tax"] as object) ?? {}), ...taxMessages },
  "team": { ...((base["team"] as object) ?? {}), ...teamMessages },
  "webhooks": { ...((base["webhooks"] as object) ?? {}), ...webhooksMessages },
};

export function Providers({ children }: { children: React.ReactNode }) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { staleTime: 60 * 1000, retry: 1 },
        },
      })
  );

  // The saved interface language (Settings > Preferences, synced on login by
  // PreferencesSync). The first render is always English, matching the server
  // render; another locale's messages load on demand and then replace it.
  const locale = useUIStore((s) => s.locale) ?? "en";
  const [active, setActive] = useState<{ locale: Locale; messages: Record<string, unknown> }>({
    locale: "en",
    messages,
  });

  useEffect(() => {
    let cancelled = false;
    loadLocaleMessages(locale, messages)
      .then((loaded) => {
        if (!cancelled) setActive({ locale: loaded === messages ? "en" : locale, messages: loaded });
      })
      .catch(() => {
        if (!cancelled) setActive({ locale: "en", messages });
      });
    return () => {
      cancelled = true;
    };
  }, [locale]);

  useEffect(() => {
    if (typeof document !== "undefined") document.documentElement.lang = active.locale;
  }, [active.locale]);

  return (
    <NextIntlClientProvider
      locale={active.locale}
      timeZone="America/New_York"
      messages={active.messages as AbstractIntlMessages}
    >
      <QueryClientProvider client={queryClient}>
        {children}
        <Toaster position="top-right" />
      </QueryClientProvider>
    </NextIntlClientProvider>
  );
}
