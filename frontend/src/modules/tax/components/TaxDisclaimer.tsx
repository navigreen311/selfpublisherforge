"use client";

import { AlertTriangle } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { useTranslations } from "@/hooks/use-translations";

/**
 * Same text as the backend's TAX_DISCLAIMER (app/modules/tax/schemas.py).
 * Shown until the API's own `disclaimer` field arrives, so a tax figure is
 * never on screen without it.
 */
export const TAX_DISCLAIMER_FALLBACK =
  "Estimates only, not tax advice. These figures are computed from the royalty reports and expenses " +
  "you entered, using the assumptions stated with them. SelfPublisherForge is not a tax advisor; " +
  "confirm amounts and deadlines with a qualified tax professional.";

/** Required next to every tax figure. Do not hide or remove. */
export function TaxDisclaimer({ text }: { text?: string | null }) {
  const t = useTranslations("tax");
  return (
    <Alert data-testid="tax-disclaimer">
      <AlertTriangle className="h-4 w-4" aria-hidden="true" />
      <AlertTitle>{t("disclaimerTitle")}</AlertTitle>
      <AlertDescription>{text || TAX_DISCLAIMER_FALLBACK}</AlertDescription>
    </Alert>
  );
}
