"use client";

import { useTranslations } from "@/hooks/use-translations";
import { ForecastDashboard } from "@/modules/forecast/components/ForecastDashboard";

export default function ForecastPage() {
  const t = useTranslations("forecast");

  return (
    <div className="space-y-4 px-4 sm:space-y-6 sm:px-6 lg:px-0">
      <div>
        <h1 className="text-xl font-bold tracking-tight sm:text-2xl">{t("title")}</h1>
        <p className="text-muted-foreground">{t("subtitle")}</p>
      </div>
      <ForecastDashboard />
    </div>
  );
}
