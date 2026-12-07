"use client";

import Link from "next/link";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { extractApiError } from "@/hooks/use-api";
import { useTranslations } from "@/hooks/use-translations";
import {
  useCancelProofOrder,
  useMarkProofOrderDelivered,
  useProofOrder,
  useQuoteProofOrder,
  useRefreshProofOrder,
  useSubmitProofOrder,
} from "../hooks";
import type { ProofOrderDetail } from "../types";
import { StatusBadge } from "./StatusBadge";

const POLLABLE = new Set(["submitted", "in_production", "shipped"]);

function fmt(value: string | null) {
  return value ? new Date(value).toLocaleString() : "";
}

export function ProofOrderDetailView({ id }: { id: string }) {
  const t = useTranslations("proof-orders");
  const { data: order, isLoading, isError } = useProofOrder(id);
  const quote = useQuoteProofOrder();
  const submit = useSubmitProofOrder();
  const cancel = useCancelProofOrder();
  const refresh = useRefreshProofOrder();
  const delivered = useMarkProofOrderDelivered();

  const onError = (error: unknown) => toast.error(extractApiError(error));
  const notifyFailure = (o: ProofOrderDetail) => {
    if (o.status === "failed" && o.failure_reason) toast.error(o.failure_reason);
  };

  if (isLoading) return <p className="text-sm text-muted-foreground">{t("loading")}</p>;
  if (isError || !order) return <p className="text-sm text-destructive">{t("detail.notFound")}</p>;

  const quoteExpired = order.quote ? new Date(order.quote.expires_at).getTime() < Date.now() : false;
  const busy = quote.isPending || submit.isPending || cancel.isPending || refresh.isPending || delivered.isPending;

  return (
    <div className="space-y-6">
      <Link href="/proof-orders" className="text-sm text-muted-foreground hover:underline">
        ← {t("detail.back")}
      </Link>

      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-bold">{order.book_title ?? order.book_id}</h1>
        <StatusBadge status={order.status} />
      </div>

      {order.vendor_order_id && (
        <p className="text-sm text-muted-foreground">
          {t("detail.vendorJob", { id: order.vendor_order_id, status: order.vendor_status ?? "" })}
          {order.tracking_url && (
            <>
              {" · "}
              <a href={order.tracking_url} target="_blank" rel="noopener noreferrer" className="underline">
                {t("detail.tracking")}
              </a>
            </>
          )}
        </p>
      )}

      {order.status === "failed" && order.failure_reason && (
        <Card className="border-destructive/50 p-4" role="alert">
          <p className="font-semibold">{t("detail.failure")}</p>
          <p className="mt-1 text-sm">{order.failure_reason}</p>
        </Card>
      )}

      <div className="grid gap-6 md:grid-cols-2">
        <Card className="space-y-3 p-6">
          <h2 className="font-semibold">{t("detail.quote")}</h2>
          {order.quote ? (
            <dl className="grid grid-cols-2 gap-1 text-sm" data-testid="proof-quote">
              <dt>{t("detail.subtotal")}</dt>
              <dd className="text-right">{order.quote.subtotal}</dd>
              <dt>{t("detail.shippingCost")}</dt>
              <dd className="text-right">{order.quote.shipping}</dd>
              <dt>{t("detail.tax")}</dt>
              <dd className="text-right">{order.quote.tax}</dd>
              <dt className="font-semibold">{t("detail.total")}</dt>
              <dd className="text-right font-semibold">
                {order.quote.total} {order.quote.currency}
              </dd>
              <dd className="col-span-2 text-xs text-muted-foreground">
                {t("detail.quoteExpires", { date: fmt(order.quote.expires_at) })}
              </dd>
            </dl>
          ) : null}

          {order.status === "draft" && (
            <div className="flex flex-wrap gap-2">
              <Button
                variant={order.quote && !quoteExpired ? "outline" : "default"}
                disabled={busy}
                onClick={() => quote.mutate(order.id, { onError })}
              >
                {quote.isPending ? t("detail.quoting") : order.quote ? t("detail.requote") : t("detail.getQuote")}
              </Button>
              {order.quote && !quoteExpired && (
                <Button
                  disabled={busy}
                  onClick={() =>
                    submit.mutate(
                      { id: order.id, confirm_total: order.quote!.total, currency: order.quote!.currency },
                      { onSuccess: notifyFailure, onError },
                    )
                  }
                >
                  {submit.isPending
                    ? t("detail.submitting")
                    : t("detail.submit", { total: order.quote.total, currency: order.quote.currency })}
                </Button>
              )}
            </div>
          )}
          {order.status === "draft" && order.quote && !quoteExpired && (
            <p className="text-xs text-muted-foreground">{t("detail.submitHint")}</p>
          )}
        </Card>

        <Card className="space-y-2 p-6 text-sm">
          <h2 className="font-semibold">{t("detail.address")}</h2>
          <address className="not-italic">
            {order.shipping_address.name}
            <br />
            {order.shipping_address.street1}
            {order.shipping_address.street2 ? `, ${order.shipping_address.street2}` : ""}
            <br />
            {order.shipping_address.city} {order.shipping_address.state_code ?? ""} {order.shipping_address.postcode}
            <br />
            {order.shipping_address.country_code}
          </address>
        </Card>
      </div>

      <div className="flex flex-wrap gap-2">
        {order.can_cancel && (
          <Button variant="destructive" disabled={busy} onClick={() => cancel.mutate(order.id, { onError })}>
            {cancel.isPending ? t("detail.cancelling") : t("detail.cancel")}
          </Button>
        )}
        {POLLABLE.has(order.status) && (
          <Button variant="outline" disabled={busy} onClick={() => refresh.mutate(order.id, { onError })}>
            {t("detail.refresh")}
          </Button>
        )}
        {order.status === "shipped" && (
          <Button disabled={busy} onClick={() => delivered.mutate(order.id, { onError })}>
            {t("detail.markDelivered")}
          </Button>
        )}
      </div>
      {order.can_cancel && <p className="text-xs text-muted-foreground">{t("detail.cancelHint")}</p>}

      <Card className="p-6">
        <h2 className="mb-3 font-semibold">{t("detail.history")}</h2>
        <ol className="space-y-2 text-sm" data-testid="proof-history">
          {order.history.map((event, i) => (
            <li key={`${event.occurred_at}-${i}`} className="flex flex-wrap gap-x-3">
              <span className="text-muted-foreground">{fmt(event.occurred_at)}</span>
              <span className="font-medium">{t(`status.${event.to_status}`)}</span>
              <span className="text-muted-foreground">({t(`detail.source.${event.source}`)})</span>
              {event.detail && <span>{event.detail}</span>}
            </li>
          ))}
        </ol>
      </Card>
    </div>
  );
}
