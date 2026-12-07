"use client";

import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { extractApiError } from "@/hooks/use-api";
import { useTranslations } from "@/hooks/use-translations";
import { useCreateProofOrder, usePrintExports } from "../hooks";
import { SHIPPING_LEVELS, type ProofOrderDetail, type ShippingAddress, type ShippingLevel } from "../types";

const EMPTY_ADDRESS: ShippingAddress = {
  name: "",
  street1: "",
  street2: "",
  city: "",
  state_code: "",
  postcode: "",
  country_code: "",
  phone_number: "",
  email: "",
};

const ADDRESS_FIELDS: { key: keyof ShippingAddress; label: string; required: boolean; type?: string }[] = [
  { key: "name", label: "form.name", required: true },
  { key: "street1", label: "form.street1", required: true },
  { key: "street2", label: "form.street2", required: false },
  { key: "city", label: "form.city", required: true },
  { key: "state_code", label: "form.stateCode", required: false },
  { key: "postcode", label: "form.postcode", required: true },
  { key: "country_code", label: "form.countryCode", required: true },
  { key: "phone_number", label: "form.phone", required: true, type: "tel" },
  { key: "email", label: "form.email", required: true, type: "email" },
];

export function CreateProofOrderForm({ onCreated }: { onCreated: (order: ProofOrderDetail) => void }) {
  const t = useTranslations("proof-orders");
  const { data: exports = [], isLoading } = usePrintExports();
  const createOrder = useCreateProofOrder();

  const [exportId, setExportId] = useState("");
  const [coverUrl, setCoverUrl] = useState("");
  const [quantity, setQuantity] = useState(1);
  const [shippingLevel, setShippingLevel] = useState<ShippingLevel>("MAIL");
  const [address, setAddress] = useState<ShippingAddress>(EMPTY_ADDRESS);

  const selected = exports.find((e) => e.export_job_id === exportId);

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!selected) return;
    const cleaned: ShippingAddress = {
      ...address,
      street2: address.street2 || null,
      state_code: address.state_code || null,
    };
    createOrder.mutate(
      {
        book_id: selected.book_id,
        export_job_id: selected.export_job_id,
        quantity,
        shipping_level: shippingLevel,
        cover_url: coverUrl,
        shipping_address: cleaned,
      },
      {
        onSuccess: (order) => onCreated(order),
        onError: (error) => toast.error(extractApiError(error)),
      },
    );
  }

  if (!isLoading && exports.length === 0) {
    return <p className="text-sm text-muted-foreground">{t("form.noExports")}</p>;
  }

  return (
    <form onSubmit={onSubmit} className="space-y-4" aria-label={t("newOrder")}>
      <div className="space-y-1">
        <Label htmlFor="po-export">{t("form.export")}</Label>
        <select
          id="po-export"
          className="flex h-10 w-full rounded-md border border-input bg-background px-3 text-sm"
          value={exportId}
          onChange={(e) => setExportId(e.target.value)}
          required
        >
          <option value="">{t("form.exportPlaceholder")}</option>
          {exports.map((e) => (
            <option key={e.export_job_id} value={e.export_job_id}>
              {t("form.exportOption", {
                title: e.book_title,
                pages: e.page_count ?? "?",
                date: new Date(e.created_at).toLocaleDateString(),
              })}
            </option>
          ))}
        </select>
      </div>

      <div className="grid gap-4 sm:grid-cols-3">
        <div className="space-y-1 sm:col-span-3">
          <Label htmlFor="po-cover">{t("form.coverUrl")}</Label>
          <Input
            id="po-cover"
            type="url"
            pattern="https://.*"
            value={coverUrl}
            onChange={(e) => setCoverUrl(e.target.value)}
            required
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="po-quantity">{t("form.quantity")}</Label>
          <Input
            id="po-quantity"
            type="number"
            min={1}
            max={10}
            value={quantity}
            onChange={(e) => setQuantity(Number(e.target.value))}
            required
          />
        </div>
        <div className="space-y-1 sm:col-span-2">
          <Label htmlFor="po-shipping">{t("form.shippingLevel")}</Label>
          <select
            id="po-shipping"
            className="flex h-10 w-full rounded-md border border-input bg-background px-3 text-sm"
            value={shippingLevel}
            onChange={(e) => setShippingLevel(e.target.value as ShippingLevel)}
          >
            {SHIPPING_LEVELS.map((level) => (
              <option key={level} value={level}>
                {t(`shipping.${level}`)}
              </option>
            ))}
          </select>
        </div>
      </div>

      <fieldset className="space-y-3">
        <legend className="text-sm font-semibold">{t("form.address")}</legend>
        <div className="grid gap-3 sm:grid-cols-2">
          {ADDRESS_FIELDS.map((field) => (
            <div className="space-y-1" key={field.key}>
              <Label htmlFor={`po-${field.key}`}>{t(field.label)}</Label>
              <Input
                id={`po-${field.key}`}
                type={field.type ?? "text"}
                value={address[field.key] ?? ""}
                onChange={(e) => setAddress({ ...address, [field.key]: e.target.value })}
                required={field.required}
                maxLength={field.key === "country_code" ? 2 : undefined}
              />
            </div>
          ))}
        </div>
        <p className="text-xs text-muted-foreground">{t("form.privacy")}</p>
      </fieldset>

      <Button type="submit" disabled={!selected || createOrder.isPending}>
        {createOrder.isPending ? t("form.creating") : t("form.create")}
      </Button>
    </form>
  );
}
