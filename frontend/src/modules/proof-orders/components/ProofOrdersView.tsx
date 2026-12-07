"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { useTranslations } from "@/hooks/use-translations";
import { useProofOrders, useProofVendor } from "../hooks";
import { CreateProofOrderForm } from "./CreateProofOrderForm";
import { StatusBadge } from "./StatusBadge";

export function ProofOrdersView() {
  const t = useTranslations("proof-orders");
  const router = useRouter();
  const vendor = useProofVendor();
  const orders = useProofOrders();
  const [creating, setCreating] = useState(false);

  const vendorReady = vendor.data?.configured === true;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold">{t("title")}</h1>
          <p className="mt-1 text-muted-foreground">{t("subtitle")}</p>
          {vendorReady && vendor.data?.vendor && (
            <p className="mt-1 text-xs text-muted-foreground">{t("vendorLabel", { vendor: vendor.data.vendor })}</p>
          )}
        </div>
        {vendorReady && (
          <Button onClick={() => setCreating((v) => !v)}>{creating ? t("closeForm") : t("newOrder")}</Button>
        )}
      </div>

      {vendor.data && !vendor.data.configured && (
        <Card className="border-destructive/50 p-4" role="alert">
          <p className="font-semibold">{t("vendorUnavailable")}</p>
          <p className="mt-1 text-sm text-muted-foreground">{vendor.data.message}</p>
        </Card>
      )}

      {creating && vendorReady && (
        <Card className="p-6">
          <CreateProofOrderForm onCreated={(order) => router.push(`/proof-orders/${order.id}`)} />
        </Card>
      )}

      <Card className="overflow-x-auto p-0">
        {orders.isLoading ? (
          <p className="p-6 text-sm text-muted-foreground">{t("loading")}</p>
        ) : orders.isError ? (
          <p className="p-6 text-sm text-destructive">{t("loadError")}</p>
        ) : !orders.data?.length ? (
          <p className="p-6 text-sm text-muted-foreground">{t("empty")}</p>
        ) : (
          <table className="w-full text-sm">
            <thead className="border-b text-left text-muted-foreground">
              <tr>
                <th className="p-3 font-medium">{t("columns.book")}</th>
                <th className="p-3 font-medium">{t("columns.status")}</th>
                <th className="p-3 font-medium">{t("columns.quantity")}</th>
                <th className="p-3 font-medium">{t("columns.total")}</th>
                <th className="p-3 font-medium">{t("columns.created")}</th>
              </tr>
            </thead>
            <tbody>
              {orders.data.map((order) => (
                <tr key={order.id} className="border-b last:border-0">
                  <td className="p-3">
                    <Link className="font-medium underline-offset-2 hover:underline" href={`/proof-orders/${order.id}`}>
                      {order.book_title ?? order.book_id}
                    </Link>
                  </td>
                  <td className="p-3">
                    <StatusBadge status={order.status} />
                  </td>
                  <td className="p-3">{order.quantity}</td>
                  <td className="p-3">{order.quote ? `${order.quote.total} ${order.quote.currency}` : "—"}</td>
                  <td className="p-3">{new Date(order.created_at).toLocaleDateString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
