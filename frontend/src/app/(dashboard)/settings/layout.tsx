"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTranslations } from "@/hooks/use-translations";
import { cn } from "@/lib/utils";

// Every settings page has a tab. Preferences, Webhooks and Privacy (P-22,
// P-06, P-12) had pages but no tab, so they were reachable only by URL.
const TABS = [
  { key: "profile", href: "/settings/profile" },
  { key: "organization", href: "/settings/organization" },
  { key: "security", href: "/settings/security" },
  { key: "billing", href: "/settings/billing" },
  { key: "apiKeys", href: "/settings/api-keys" },
  { key: "notifications", href: "/settings/notifications" },
  { key: "integrations", href: "/settings/integrations" },
  { key: "preferences", href: "/settings/preferences" },
  { key: "webhooks", href: "/settings/webhooks" },
  { key: "privacy", href: "/settings/privacy" },
] as const;

export default function SettingsLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const pathname = usePathname();
  const t = useTranslations("settings.layout");

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">{t("title")}</h1>
        <p className="text-sm text-muted-foreground mt-1">{t("description")}</p>
      </div>

      {/* Tab Navigation */}
      <nav aria-label={t("tabsLabel")} className="flex border-b overflow-x-auto">
        {TABS.map((tab) => {
          const isActive = pathname === tab.href || pathname?.startsWith(`${tab.href}/`);
          return (
            <Link
              key={tab.href}
              href={tab.href}
              aria-current={isActive ? "page" : undefined}
              className={cn(
                "px-4 py-2 text-sm font-medium border-b-2 -mb-px transition-colors whitespace-nowrap",
                isActive
                  ? "border-primary text-primary"
                  : "border-transparent text-muted-foreground hover:text-foreground hover:border-border"
              )}
            >
              {t(`tabs.${tab.key}`)}
            </Link>
          );
        })}
      </nav>

      {/* Tab Content */}
      <div className="py-2">{children}</div>
    </div>
  );
}
