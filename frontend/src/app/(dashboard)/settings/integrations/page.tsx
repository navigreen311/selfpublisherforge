"use client";

import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Check, ExternalLink, Loader2, Plug } from "lucide-react";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import { extractApiError } from "@/hooks/use-api";
import { useTranslations } from "@/hooks/use-translations";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/shared/ErrorState";
import { PinToggle } from "@/modules/preferences/components/PinToggle";

const INTEGRATIONS_URL = "/api/v1/settings/integrations";

interface CredentialField {
  name: string;
  label: string;
  secret: boolean;
}

interface Integration {
  id: string;
  name: string;
  category: string;
  description: string;
  configured: boolean;
  docs_url?: string | null;
  scope: "platform" | "organization";
  connected?: boolean;
  hint?: string | null;
  last_tested_at?: string | null;
  last_test_ok?: boolean | null;
  last_test_message?: string | null;
  test_supported?: boolean;
  fields?: CredentialField[];
}

const MANAGE_ROLES = ["owner", "admin"];

function PlatformCard({ item }: { item: Integration }) {
  const t = useTranslations("preferences.integrations");
  return (
    <Card>
      <CardHeader className="pb-2">
        <div className="flex items-center justify-between">
          <CardTitle className="text-base">{item.name}</CardTitle>
          {item.configured ? (
            <Badge className="bg-green-100 text-green-800 hover:bg-green-100">
              <Check className="mr-1 h-3 w-3" /> {t("configured")}
            </Badge>
          ) : (
            <Badge variant="outline">
              <AlertTriangle className="mr-1 h-3 w-3" /> {t("notConfigured")}
            </Badge>
          )}
        </div>
        <p className="text-xs capitalize text-muted-foreground">{item.category}</p>
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-sm text-muted-foreground">{item.description}</p>
        {item.docs_url && (
          <Button asChild variant="outline" size="sm" className="w-full">
            <a href={item.docs_url} target="_blank" rel="noreferrer">
              <ExternalLink className="mr-1 h-3 w-3" /> {t("docs")}
            </a>
          </Button>
        )}
      </CardContent>
    </Card>
  );
}

function OrgCard({
  item,
  canManage,
  onChanged,
}: {
  item: Integration;
  canManage: boolean;
  onChanged: () => void;
}) {
  const t = useTranslations("preferences.integrations");
  const [editing, setEditing] = useState(false);
  const [values, setValues] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<"save" | "disconnect" | "test" | null>(null);
  const fields = item.fields ?? [];

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy("save");
    try {
      await api.put(`${INTEGRATIONS_URL}/${item.id}`, { credentials: values });
      toast.success(t("connectedToast", { name: item.name }));
      setValues({});
      setEditing(false);
      onChanged();
    } catch (err) {
      toast.error(extractApiError(err));
    } finally {
      setBusy(null);
    }
  }

  async function disconnect() {
    if (!window.confirm(t("confirmDisconnect", { name: item.name }))) return;
    setBusy("disconnect");
    try {
      await api.delete(`${INTEGRATIONS_URL}/${item.id}`);
      toast.success(t("disconnectedToast", { name: item.name }));
      onChanged();
    } catch (err) {
      toast.error(extractApiError(err));
    } finally {
      setBusy(null);
    }
  }

  async function runTest() {
    setBusy("test");
    try {
      const { data } = await api.post<{ ok: boolean | null; message: string }>(
        `${INTEGRATIONS_URL}/${item.id}/test`
      );
      if (data.ok === true) toast.success(data.message);
      else if (data.ok === false) toast.error(data.message);
      else toast.info(data.message);
      onChanged();
    } catch (err) {
      toast.error(extractApiError(err));
    } finally {
      setBusy(null);
    }
  }

  return (
    <Card data-testid={`integration-${item.id}`}>
      <CardHeader className="pb-2">
        <div className="flex items-center justify-between">
          <CardTitle className="text-base">{item.name}</CardTitle>
          {item.connected ? (
            <Badge className="bg-green-100 text-green-800 hover:bg-green-100">
              <Check className="mr-1 h-3 w-3" /> {t("connected")}
            </Badge>
          ) : (
            <Badge variant="outline">{t("notConnected")}</Badge>
          )}
        </div>
        <p className="text-xs capitalize text-muted-foreground">{item.category}</p>
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-sm text-muted-foreground">{item.description}</p>
        {item.connected && item.hint && (
          <p className="text-xs text-muted-foreground">{t("keyHint", { hint: item.hint })}</p>
        )}
        {item.connected && item.last_test_ok != null && (
          <p className="text-xs text-muted-foreground">
            {t("lastTest", { result: item.last_test_ok ? t("testOk") : t("testFailed") })}
            {item.last_test_message ? ` — ${item.last_test_message}` : ""}
          </p>
        )}

        {editing ? (
          <form className="space-y-2" onSubmit={save} aria-label={item.name}>
            {fields.map((f) => (
              <Input
                key={f.name}
                label={f.label}
                type={f.secret ? "password" : "text"}
                autoComplete="off"
                value={values[f.name] ?? ""}
                onChange={(e) => setValues({ ...values, [f.name]: e.target.value })}
                required
              />
            ))}
            <p className="text-xs text-muted-foreground">{t("secretNote")}</p>
            <div className="flex gap-2">
              <Button type="submit" size="sm" disabled={busy !== null}>
                {busy === "save" && <Loader2 className="mr-1 h-3 w-3 animate-spin" />}
                {t("save")}
              </Button>
              <Button type="button" size="sm" variant="ghost" onClick={() => setEditing(false)}>
                {t("cancel")}
              </Button>
            </div>
          </form>
        ) : canManage ? (
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" onClick={() => setEditing(true)} disabled={busy !== null}>
              {item.connected ? t("replace") : t("connect")}
            </Button>
            {item.connected && (
              <>
                <Button size="sm" variant="outline" onClick={runTest} disabled={busy !== null}>
                  {busy === "test" && <Loader2 className="mr-1 h-3 w-3 animate-spin" />}
                  {busy === "test" ? t("testing") : t("test")}
                </Button>
                <Button size="sm" variant="ghost" onClick={disconnect} disabled={busy !== null}>
                  {t("disconnect")}
                </Button>
              </>
            )}
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}

export default function IntegrationsPage() {
  const t = useTranslations("preferences.integrations");
  const role = useAuthStore((s) => s.user?.role);
  const canManage = MANAGE_ROLES.includes(String(role ?? ""));
  const [integrations, setIntegrations] = useState<Integration[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const res = await api.get(`${INTEGRATIONS_URL}/status`);
      setIntegrations((res.data as { integrations: Integration[] }).integrations);
    } catch {
      setError(t("loadError"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    load();
  }, [load]);

  const platform = integrations.filter((i) => i.scope !== "organization");
  const org = integrations.filter((i) => i.scope === "organization");

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold">
            <Plug className="h-6 w-6" /> {t("heading")}
          </h1>
          <p className="text-sm text-muted-foreground">{t("description")}</p>
        </div>
        <PinToggle itemType="page" itemId="/settings/integrations" label={t("heading")} />
      </div>

      {loading ? (
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {[...Array(4)].map((_, i) => (
            <Skeleton key={i} className="h-36 w-full" />
          ))}
        </div>
      ) : error ? (
        <ErrorState message={error} onRetry={load} />
      ) : (
        <>
          <section className="space-y-3" aria-labelledby="org-integrations">
            <h2 id="org-integrations" className="text-lg font-semibold">
              {t("organizationHeading")}
            </h2>
            {!canManage && <p className="text-xs text-muted-foreground">{t("manageNote")}</p>}
            <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
              {org.map((i) => (
                <OrgCard key={i.id} item={i} canManage={canManage} onChanged={load} />
              ))}
            </div>
          </section>
          <section className="space-y-3" aria-labelledby="platform-integrations">
            <h2 id="platform-integrations" className="text-lg font-semibold">
              {t("platformHeading")}
            </h2>
            <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
              {platform.map((i) => (
                <PlatformCard key={i.id} item={i} />
              ))}
            </div>
          </section>
        </>
      )}
    </div>
  );
}
