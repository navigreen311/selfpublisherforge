"use client";

import { NextIntlClientProvider, useLocale, useMessages, useTimeZone, type AbstractIntlMessages } from "next-intl";
import webhooksMessages from "@/messages/en/webhooks.json";
import { WebhooksManager } from "@/modules/webhooks/components/WebhooksManager";

/**
 * The app-wide client provider (src/components/providers.tsx) does not load
 * the namespace files P-00 created for the platform-sprint pages, so
 * useTranslations("webhooks") would find nothing. Until that shared file is
 * fixed (see PARALLEL_BUILD_ESCALATION.md), this page layers its own
 * namespace onto the inherited messages. Harmless afterwards.
 */
export default function SettingsWebhooksPage() {
  const inherited = useMessages();
  const locale = useLocale();
  const timeZone = useTimeZone();
  const messages = {
    ...inherited,
    webhooks: { ...webhooksMessages, ...((inherited?.webhooks as object | undefined) ?? {}) },
  } as AbstractIntlMessages;

  return (
    <NextIntlClientProvider locale={locale} timeZone={timeZone} messages={messages}>
      <WebhooksManager />
    </NextIntlClientProvider>
  );
}
