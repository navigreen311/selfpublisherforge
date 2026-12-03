"use client";

import Link from "next/link";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Skeleton } from "@/components/ui/skeleton";
import { Download } from "lucide-react";
import { useTranslations } from "@/hooks/use-translations";
import { useAdminBilling } from "../hooks";
import type { UsageMeterData } from "../types";

function formatNumber(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return n.toString();
}

function Meter({ label, meter, unlimited }: { label: string; meter: UsageMeterData; unlimited: string }) {
  const pct = meter.limit ? Math.min(100, (meter.used / meter.limit) * 100) : null;
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between text-sm">
        <span className="font-medium">{label}</span>
        <span className="text-muted-foreground">
          {formatNumber(meter.used)} / {meter.limit === null ? unlimited : formatNumber(meter.limit)}
        </span>
      </div>
      {pct !== null && <Progress value={pct} className="h-2" aria-label={label} />}
      <p className="text-xs text-muted-foreground">{meter.basis}</p>
    </div>
  );
}

/**
 * An organization's plan, Stripe subscription state and usage, as the
 * backend reports them (GET /api/v1/admin/billing). Usage figures carry the
 * basis they are counted from. Plan changes happen on the billing settings
 * page (Stripe checkout / portal), not here.
 */
export function BillingOverview({ orgId }: { orgId?: string }) {
  const t = useTranslations("admin");
  const { data: billing, isLoading, error } = useAdminBilling(orgId);

  if (error) {
    return (
      <div className="bg-red-50 border border-red-200 rounded-md p-4" role="alert">
        <p className="text-red-800">{t("billing.failedToLoad")}</p>
      </div>
    );
  }

  if (isLoading) {
    return (
      <div className="space-y-6" data-testid="billing-loading">
        <Skeleton className="h-32 w-full" />
        <Skeleton className="h-64 w-full" />
      </div>
    );
  }

  if (!billing) {
    return <div className="text-center text-muted-foreground py-8">{t("billing.noData")}</div>;
  }

  const unlimited = t("billing.unlimited");

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <CardTitle>{t("billing.currentPlan")}</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2">
          <p className="text-2xl font-bold">
            {t("billing.planLine", { name: billing.plan_name, price: billing.plan_price.toFixed(2) })}
          </p>
          <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
            {billing.subscription_status && <Badge variant="secondary">{billing.subscription_status}</Badge>}
            {billing.cancel_at_period_end && <Badge variant="destructive">{t("billing.cancelsAtPeriodEnd")}</Badge>}
            {billing.next_billing && (
              <span>{t("billing.renews", { date: new Date(billing.next_billing).toLocaleDateString() })}</span>
            )}
            {!billing.has_stripe_customer && <span>{t("billing.noStripeCustomer")}</span>}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t("billing.usage")}</CardTitle>
        </CardHeader>
        <CardContent className="space-y-6">
          <Meter label={t("billing.projects")} meter={billing.usage.projects} unlimited={unlimited} />
          <Meter label={t("billing.aiGenerationsToday")} meter={billing.usage.ai_generations_today} unlimited={unlimited} />
          <Meter label={t("billing.aiTokensMonth")} meter={billing.usage.ai_tokens_month} unlimited={unlimited} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t("billing.invoiceHistory")}</CardTitle>
        </CardHeader>
        <CardContent>
          {billing.invoices.length === 0 ? (
            <p className="text-center text-muted-foreground py-8">{t("billing.noInvoices")}</p>
          ) : (
            <div className="border rounded-lg">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t("billing.date")}</TableHead>
                    <TableHead>{t("billing.description")}</TableHead>
                    <TableHead>{t("billing.amount")}</TableHead>
                    <TableHead>{t("billing.status")}</TableHead>
                    <TableHead className="text-right">{t("billing.pdf")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {billing.invoices.map((invoice) => (
                    <TableRow key={invoice.id}>
                      <TableCell>
                        {invoice.created_at ? new Date(invoice.created_at).toLocaleDateString() : "—"}
                      </TableCell>
                      <TableCell>{invoice.description ?? "—"}</TableCell>
                      <TableCell>
                        {invoice.amount.toFixed(2)} {invoice.currency ?? ""}
                      </TableCell>
                      <TableCell>
                        <Badge variant={invoice.status === "paid" ? "default" : "secondary"}>
                          {invoice.status ?? "—"}
                        </Badge>
                      </TableCell>
                      <TableCell className="text-right">
                        {invoice.pdf_url && (
                          <Button variant="ghost" size="sm" asChild>
                            <a href={invoice.pdf_url} download>
                              <Download className="h-4 w-4 mr-1" />
                              {t("billing.downloadPdf")}
                            </a>
                          </Button>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
        </CardContent>
      </Card>

      <Button variant="outline" asChild>
        <Link href="/settings/billing">{t("billing.manageSubscription")}</Link>
      </Button>
    </div>
  );
}
