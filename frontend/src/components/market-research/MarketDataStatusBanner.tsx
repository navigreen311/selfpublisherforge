"use client";

import { AlertTriangle } from "lucide-react";
import { useMarketDataStatus } from "@/modules/market/hooks";
import { useTranslations } from "@/hooks/use-translations";

/**
 * Says plainly when market figures are not real Amazon data.
 *
 * - not_connected: no PA-API credentials; every market-data request is
 *   refused (503 MARKET_DATA_NOT_CONNECTED), so the tabs show no figures.
 * - sample: synthetic test data (only ever injected in tests or demos).
 *
 * Renders nothing when connected to PA-API or while the status is unknown.
 */
export function MarketDataStatusBanner() {
  const t = useTranslations("market");
  const { data } = useMarketDataStatus();

  if (!data || data.data_source === "amazon_paapi") return null;

  const isSample = data.data_source === "sample";
  return (
    <div
      role="status"
      data-testid="market-data-status"
      data-source={data.data_source}
      className="flex gap-3 rounded-lg border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-950/30 dark:text-amber-200"
    >
      <AlertTriangle className="h-5 w-5 flex-shrink-0" aria-hidden="true" />
      <div>
        <p className="font-semibold">
          {isSample ? t("dataStatus.sampleTitle") : t("dataStatus.notConnectedTitle")}
        </p>
        <p className="mt-1">
          {isSample ? t("dataStatus.sampleBody") : t("dataStatus.notConnectedBody")}
        </p>
      </div>
    </div>
  );
}
