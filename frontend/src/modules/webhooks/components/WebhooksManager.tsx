"use client";

import { useState, type FormEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { useTranslations } from "@/hooks/use-translations";
import {
  useCreateWebhookEndpoint,
  useDeleteWebhookEndpoint,
  useRotateWebhookSecret,
  useSendWebhookTest,
  useUpdateWebhookEndpoint,
  useWebhookEndpoints,
  useWebhookEventTypes,
} from "../hooks";
import type { EndpointStatus, WebhookEndpoint } from "../types";
import { DeliveriesPanel } from "./DeliveriesPanel";

const ALL = "*";

const statusVariant: Record<EndpointStatus, "default" | "secondary" | "destructive"> = {
  active: "default",
  inactive: "secondary",
  disabled: "destructive",
};

function errorMessage(err: unknown): string {
  const data = (err as { response?: { data?: { message?: string; detail?: unknown } } })?.response?.data;
  if (data?.message) return data.message;
  if (typeof data?.detail === "string") return data.detail;
  return err instanceof Error ? err.message : String(err);
}

/** Shows a just-issued secret once, with a copy button. */
function SecretReveal({ title, secret, onDismiss }: { title: string; secret: string; onDismiss: () => void }) {
  const t = useTranslations("webhooks");
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(secret);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div role="alert" className="rounded-lg border border-amber-300 bg-amber-50 p-4" data-testid="secret-reveal">
      <p className="font-semibold">{title}</p>
      <p className="text-sm text-amber-900">{t("secret.warning")}</p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <code className="break-all rounded bg-white px-2 py-1 text-sm" data-testid="secret-value">
          {secret}
        </code>
        <Button size="sm" variant="outline" onClick={copy}>
          {copied ? t("secret.copied") : t("secret.copy")}
        </Button>
        <Button size="sm" onClick={onDismiss}>
          {t("secret.dismiss")}
        </Button>
      </div>
    </div>
  );
}

function CreateEndpointForm({ onCreated }: { onCreated: (secret: string) => void }) {
  const t = useTranslations("webhooks");
  const { data: eventTypes } = useWebhookEventTypes();
  const create = useCreateWebhookEndpoint();
  const [url, setUrl] = useState("");
  const [description, setDescription] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);

  const toggle = (type: string) =>
    setSelected((cur) => (cur.includes(type) ? cur.filter((x) => x !== type) : [...cur, type]));

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!url.trim()) return setError(t("create.urlRequired"));
    if (selected.length === 0) return setError(t("create.eventsRequired"));
    try {
      const created = await create.mutateAsync({
        url: url.trim(),
        event_types: selected.includes(ALL) ? [ALL] : selected,
        description: description.trim() || null,
      });
      setUrl("");
      setDescription("");
      setSelected([]);
      onCreated(created.secret);
    } catch (err) {
      setError(t("create.failed", { error: errorMessage(err) }));
    }
  };

  const subscribable = (eventTypes ?? []).filter((e) => e.type !== "webhook.test");

  return (
    <form onSubmit={submit} className="space-y-3 rounded-lg border bg-white p-4" aria-label={t("create.heading")}>
      <h3 className="font-semibold">{t("create.heading")}</h3>
      <Input
        label={t("create.url")}
        placeholder={t("create.urlPlaceholder")}
        value={url}
        onChange={(e) => setUrl(e.target.value)}
        type="url"
      />
      <Input label={t("create.description")} value={description} onChange={(e) => setDescription(e.target.value)} />
      <fieldset>
        <legend className="text-sm font-medium">{t("create.events")}</legend>
        <div className="mt-1 grid gap-1 sm:grid-cols-2">
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={selected.includes(ALL)} onChange={() => toggle(ALL)} />
            {t("create.allEvents")}
          </label>
          {subscribable.map((e) => (
            <label key={e.type} className="flex items-center gap-2 text-sm" title={`${e.description} (${e.emitted_by})`}>
              <input
                type="checkbox"
                checked={selected.includes(e.type)}
                disabled={selected.includes(ALL)}
                onChange={() => toggle(e.type)}
              />
              <span className="font-mono">{e.type}</span>
            </label>
          ))}
        </div>
      </fieldset>
      {error && (
        <p role="alert" className="text-sm text-red-700">
          {error}
        </p>
      )}
      <Button type="submit" disabled={create.isPending}>
        {create.isPending ? t("create.submitting") : t("create.submit")}
      </Button>
    </form>
  );
}

function EndpointRow({
  endpoint,
  onRotated,
}: {
  endpoint: WebhookEndpoint;
  onRotated: (secret: string) => void;
}) {
  const t = useTranslations("webhooks");
  const update = useUpdateWebhookEndpoint();
  const remove = useDeleteWebhookEndpoint();
  const rotate = useRotateWebhookSecret();
  const sendTest = useSendWebhookTest();
  const [showDeliveries, setShowDeliveries] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const onRotate = async () => {
    if (!window.confirm(t("actions.rotateConfirm"))) return;
    try {
      const res = await rotate.mutateAsync({ id: endpoint.id, overlapHours: 24 });
      onRotated(res.secret);
    } catch (err) {
      setNotice(errorMessage(err));
    }
  };

  const onTest = async () => {
    try {
      await sendTest.mutateAsync(endpoint.id);
      setNotice(t("actions.testQueued"));
      setShowDeliveries(true);
    } catch (err) {
      setNotice(errorMessage(err));
    }
  };

  const onDelete = async () => {
    if (!window.confirm(t("actions.deleteConfirm"))) return;
    await remove.mutateAsync(endpoint.id);
  };

  return (
    <li className="rounded-lg border bg-white p-4" data-testid={`endpoint-${endpoint.id}`}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="break-all font-mono text-sm">{endpoint.url}</p>
          {endpoint.description && <p className="text-sm text-gray-500">{endpoint.description}</p>}
          <p className="mt-1 text-xs text-gray-500">
            {t("table.events")}: <span className="font-mono">{endpoint.event_types.join(", ")}</span>
          </p>
          <p className="text-xs text-gray-500">
            {t("table.lastDelivery")}:{" "}
            {endpoint.last_delivery_at
              ? `${new Date(endpoint.last_delivery_at).toLocaleString()} (${endpoint.last_response_code ?? "—"})`
              : t("table.never")}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Badge variant={statusVariant[endpoint.status]}>{t(`status.${endpoint.status}`)}</Badge>
          <label className="flex items-center gap-2 text-sm">
            <Switch
              checked={endpoint.is_active}
              aria-label={t("actions.toggle")}
              onCheckedChange={(checked) => update.mutate({ id: endpoint.id, data: { is_active: checked } })}
            />
          </label>
        </div>
      </div>
      {endpoint.status === "disabled" && endpoint.disabled_reason && (
        <p className="mt-2 text-sm text-red-700">{t("disabledReason", { reason: endpoint.disabled_reason })}</p>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        <Button size="sm" variant="outline" onClick={onTest} disabled={sendTest.isPending}>
          {t("actions.sendTest")}
        </Button>
        <Button size="sm" variant="outline" onClick={onRotate} disabled={rotate.isPending}>
          {t("actions.rotate")}
        </Button>
        <Button size="sm" variant="outline" onClick={() => setShowDeliveries((v) => !v)}>
          {showDeliveries ? t("actions.hideDeliveries") : t("actions.deliveries")}
        </Button>
        <Button size="sm" variant="destructive" onClick={onDelete} disabled={remove.isPending}>
          {t("actions.delete")}
        </Button>
      </div>
      {notice && (
        <p role="status" className="mt-2 text-sm text-gray-700">
          {notice}
        </p>
      )}
      {showDeliveries && <DeliveriesPanel endpointId={endpoint.id} />}
    </li>
  );
}

export function WebhooksManager() {
  const t = useTranslations("webhooks");
  const { data: endpoints, isLoading, isError } = useWebhookEndpoints();
  const [revealed, setRevealed] = useState<{ title: string; secret: string } | null>(null);

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-lg font-semibold">{t("title")}</h2>
        <p className="text-sm text-gray-500">{t("subtitle")}</p>
        <p className="mt-1 text-xs text-gray-500">{t("docsHint")}</p>
      </div>

      {revealed && (
        <SecretReveal title={revealed.title} secret={revealed.secret} onDismiss={() => setRevealed(null)} />
      )}

      <CreateEndpointForm onCreated={(secret) => setRevealed({ title: t("secret.createdTitle"), secret })} />

      {isLoading ? (
        <p className="text-sm text-gray-500">{t("loading")}</p>
      ) : isError ? (
        <p role="alert" className="text-sm text-red-700">
          {t("loadError")}
        </p>
      ) : !endpoints || endpoints.length === 0 ? (
        <p className="text-sm text-gray-500">{t("empty")}</p>
      ) : (
        <ul className="space-y-3">
          {endpoints.map((ep) => (
            <EndpointRow
              key={ep.id}
              endpoint={ep}
              onRotated={(secret) => setRevealed({ title: t("secret.rotatedTitle"), secret })}
            />
          ))}
        </ul>
      )}
    </div>
  );
}
