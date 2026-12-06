"use client";

import { Badge } from "@/components/ui/badge";
import { useTranslations } from "@/hooks/use-translations";
import type { ProofOrderStatus } from "../types";

const VARIANT: Record<ProofOrderStatus, "default" | "secondary" | "destructive" | "outline"> = {
  draft: "outline",
  submitted: "secondary",
  in_production: "secondary",
  shipped: "default",
  delivered: "default",
  cancelled: "outline",
  failed: "destructive",
};

export function StatusBadge({ status }: { status: ProofOrderStatus }) {
  const t = useTranslations("proof-orders");
  return (
    <Badge variant={VARIANT[status]} data-testid="proof-status">
      {t(`status.${status}`)}
    </Badge>
  );
}
