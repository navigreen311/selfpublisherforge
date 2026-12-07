"use client";

import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useTranslations } from "@/hooks/use-translations";
import { useWebhookDeliveries, useWebhookDelivery } from "../hooks";
import type { DeliveryStatus } from "../types";

const STATUS_FILTERS: Array<DeliveryStatus | ""> = ["", "pending", "succeeded", "failed", "cancelled"];

const statusVariant: Record<DeliveryStatus, "default" | "secondary" | "destructive" | "outline"> = {
  succeeded: "default",
  pending: "secondary",
  failed: "destructive",
  cancelled: "outline",
};

function formatTime(value: string | null): string {
  return value ? new Date(value).toLocaleString() : "";
}

export function DeliveryDetail({ deliveryId, onClose }: { deliveryId: string; onClose: () => void }) {
  const t = useTranslations("webhooks");
  const { data, isLoading } = useWebhookDelivery(deliveryId);

  return (
    <div className="mt-3 rounded-md border bg-gray-50 p-3" data-testid="delivery-detail">
      <div className="flex items-center justify-between">
        <h4 className="text-sm font-semibold">{t("deliveries.attemptHeading")}</h4>
        <Button variant="ghost" size="sm" onClick={onClose}>
          {t("deliveries.close")}
        </Button>
      </div>
      {isLoading || !data ? (
        <p className="text-sm text-gray-500">{t("loading")}</p>
      ) : (
        <>
          <ol className="mt-2 space-y-2">
            {data.attempts.map((a) => (
              <li key={a.id} className="rounded border bg-white p-2 text-xs">
                <div className="flex flex-wrap gap-3">
                  <span className="font-medium">#{a.attempt_number}</span>
                  <span className={a.success ? "text-green-700" : "text-red-700"}>
                    {a.status_code ?? t("deliveries.noResponse")}
                  </span>
                  {a.latency_ms !== null && <span>{t("deliveries.latency", { ms: a.latency_ms })}</span>}
                  <span className="text-gray-500">{formatTime(a.created_at)}</span>
                </div>
                {a.error && <p className="mt-1 text-red-700">{a.error}</p>}
                {a.response_body && (
                  <pre className="mt-1 max-h-32 overflow-auto whitespace-pre-wrap break-all text-gray-700">
                    {a.response_body}
                  </pre>
                )}
              </li>
            ))}
          </ol>
          <details className="mt-2 text-xs">
            <summary className="cursor-pointer">{t("deliveries.payload")}</summary>
            <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-all">
              {JSON.stringify(data.payload, null, 2)}
            </pre>
          </details>
        </>
      )}
    </div>
  );
}

export function DeliveriesPanel({ endpointId }: { endpointId: string }) {
  const t = useTranslations("webhooks");
  const [status, setStatus] = useState<DeliveryStatus | "">("");
  const [openId, setOpenId] = useState<string | null>(null);
  const { data, isLoading } = useWebhookDeliveries(endpointId, status || undefined);

  return (
    <div className="mt-2 rounded-md border p-3" data-testid={`deliveries-${endpointId}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">{t("deliveries.heading")}</h3>
        <div className="flex gap-1">
          {STATUS_FILTERS.map((s) => (
            <Button
              key={s || "all"}
              size="sm"
              variant={status === s ? "default" : "outline"}
              onClick={() => setStatus(s)}
            >
              {s ? t(`deliveryStatus.${s}`) : t("deliveries.filterAll")}
            </Button>
          ))}
        </div>
      </div>
      {isLoading ? (
        <p className="mt-2 text-sm text-gray-500">{t("loading")}</p>
      ) : !data || data.items.length === 0 ? (
        <p className="mt-2 text-sm text-gray-500">{t("deliveries.empty")}</p>
      ) : (
        <table className="mt-2 w-full text-left text-xs">
          <thead className="text-gray-500">
            <tr>
              <th className="py-1">{t("deliveries.event")}</th>
              <th>{t("deliveries.status")}</th>
              <th>{t("deliveries.attempts")}</th>
              <th>{t("deliveries.code")}</th>
              <th>{t("deliveries.created")}</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {data.items.map((d) => (
              <tr key={d.id} className="border-t align-top">
                <td className="py-1 font-mono">
                  {d.event_type}
                  {d.is_test && <span className="ml-1 text-gray-500">({t("deliveries.test")})</span>}
                </td>
                <td>
                  <Badge variant={statusVariant[d.status]}>{t(`deliveryStatus.${d.status}`)}</Badge>
                  {d.status === "pending" && d.next_attempt_at && (
                    <div className="text-gray-500">
                      {t("deliveries.nextAttempt", { time: formatTime(d.next_attempt_at) })}
                    </div>
                  )}
                  {d.last_error && <div className="text-red-700">{d.last_error}</div>}
                </td>
                <td>
                  {d.attempt_count}/{d.max_attempts}
                </td>
                <td>{d.last_status_code ?? "—"}</td>
                <td>{formatTime(d.created_at)}</td>
                <td>
                  <Button variant="ghost" size="sm" onClick={() => setOpenId(openId === d.id ? null : d.id)}>
                    {t("deliveries.view")}
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {openId && <DeliveryDetail deliveryId={openId} onClose={() => setOpenId(null)} />}
    </div>
  );
}
