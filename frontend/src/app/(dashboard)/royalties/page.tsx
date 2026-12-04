"use client";

import { useTranslations } from "@/hooks/use-translations";
import { RoyaltiesDashboard } from "@/modules/royalties/components/RoyaltiesDashboard";

export default function RoyaltiesPage() {
  const t = useTranslations("royalties");

  return (
    <div className="space-y-4 px-4 sm:space-y-6 sm:px-6 lg:px-0">
      <div>
        <h1 className="text-xl font-bold tracking-tight sm:text-2xl">{t("title")}</h1>
        <p className="text-muted-foreground">{t("subtitle")}</p>
      </div>
      <RoyaltiesDashboard />
    </div>
  );
}
