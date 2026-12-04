"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { useTranslations } from "@/hooks/use-translations";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Alert, AlertDescription } from "@/components/ui/alert";

// ─── Types (mirror app/modules/privacy/schemas.py) ──────────────────────────

type RequestKind = "export" | "erasure";

interface PrivacyRequest {
  id: string;
  kind: RequestKind;
  status: string;
  created_at: string | null;
  scheduled_for: string | null;
  completed_at: string | null;
  cancelled_at: string | null;
  expires_at: string | null;
  file_size: number | null;
  error: string | null;
}

interface PrivacyRequestList {
  items: PrivacyRequest[];
  export_ttl_hours: number;
  erasure_grace_days: number;
}

const ERROR_KEYS: Record<string, string> = {
  REAUTH_FAILED: "errors.wrongPassword",
  LAST_OWNER: "errors.lastOwner",
  EXPORT_IN_PROGRESS: "errors.inProgress",
  EXPORT_EXPIRED: "errors.expired",
  ERASURE_ALREADY_SCHEDULED: "errors.alreadyScheduled",
};

function errorCode(err: unknown): string | undefined {
  const e = err as {
    response?: { status?: number; data?: { error?: { code?: string } } };
  };
  if (e?.response?.status === 410) return "EXPORT_EXPIRED";
  return e?.response?.data?.error?.code;
}

function formatDate(value: string | null): string {
  if (!value) return "";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString();
}

// ─── Page ───────────────────────────────────────────────────────────────────

export default function PrivacySettingsPage() {
  const t = useTranslations("privacy");
  const [data, setData] = useState<PrivacyRequestList | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [confirmed, setConfirmed] = useState(false);

  const showError = useCallback(
    (err: unknown) => {
      const code = errorCode(err);
      setMessage(null);
      setError(t(code && ERROR_KEYS[code] ? ERROR_KEYS[code] : "errors.generic"));
    },
    [t]
  );

  const load = useCallback(async () => {
    try {
      const res = await api.get<PrivacyRequestList>("/api/v1/privacy/requests");
      setData(res.data);
      setLoadFailed(false);
    } catch {
      setLoadFailed(true);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const requestExport = async () => {
    setBusy("export");
    setError(null);
    try {
      await api.post("/api/v1/privacy/exports");
      setMessage(t("export.requested"));
      await load();
    } catch (err) {
      showError(err);
    } finally {
      setBusy(null);
    }
  };

  const download = async (req: PrivacyRequest) => {
    setBusy(`download-${req.id}`);
    setError(null);
    try {
      const res = await api.get(`/api/v1/privacy/exports/${req.id}/download`, {
        responseType: "blob",
      });
      const url = URL.createObjectURL(res.data as Blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `selfpublisherforge-data-${req.id.slice(0, 8)}.zip`;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      URL.revokeObjectURL(url);
    } catch (err) {
      showError(err);
      await load();
    } finally {
      setBusy(null);
    }
  };

  const requestErasure = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy("erasure");
    setError(null);
    try {
      const res = await api.post<PrivacyRequest>("/api/v1/privacy/erasure", {
        password,
        confirm: confirmed,
      });
      setPassword("");
      setConfirmed(false);
      setMessage(
        t("erasure.scheduled", { date: formatDate(res.data.scheduled_for) })
      );
      await load();
    } catch (err) {
      showError(err);
    } finally {
      setBusy(null);
    }
  };

  const cancelErasure = async (req: PrivacyRequest) => {
    setBusy(`cancel-${req.id}`);
    setError(null);
    try {
      await api.post(`/api/v1/privacy/erasure/${req.id}/cancel`);
      setMessage(t("erasure.cancelled"));
      await load();
    } catch (err) {
      showError(err);
    } finally {
      setBusy(null);
    }
  };

  const items = data?.items ?? [];
  const exports = items.filter((r) => r.kind === "export");
  const latestExport = exports[0];
  const scheduled = items.find(
    (r) => r.kind === "erasure" && r.status === "scheduled"
  );
  const blocked = items.find(
    (r) => r.kind === "erasure" && r.status === "blocked"
  );
  const exportBusy =
    latestExport?.status === "pending" || latestExport?.status === "processing";

  return (
    <div className="space-y-6">
      <div>
        <h2 id="privacy-heading" className="text-lg font-semibold">
          {t("title")}
        </h2>
        <p className="text-sm text-muted-foreground">{t("description")}</p>
      </div>

      {message && (
        <Alert role="status">
          <AlertDescription>{message}</AlertDescription>
        </Alert>
      )}
      {error && (
        <Alert variant="destructive" role="alert">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      )}
      {loadFailed && (
        <Alert variant="destructive" role="alert">
          <AlertDescription>{t("loadError")}</AlertDescription>
        </Alert>
      )}
      {!data && !loadFailed && (
        <p className="text-sm text-muted-foreground">{t("loading")}</p>
      )}

      {data && (
        <>
          <Card aria-labelledby="privacy-export-title">
            <CardHeader>
              <CardTitle id="privacy-export-title">{t("export.title")}</CardTitle>
              <CardDescription>
                {t("export.description", { hours: data.export_ttl_hours })}
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="flex flex-wrap gap-2">
                <Button
                  onClick={requestExport}
                  disabled={busy !== null || exportBusy}
                >
                  {busy === "export" ? t("export.requesting") : t("export.request")}
                </Button>
                {exportBusy && (
                  <Button variant="outline" onClick={() => void load()}>
                    {t("export.refresh")}
                  </Button>
                )}
              </div>
              {exports.length === 0 ? (
                <p className="text-sm text-muted-foreground">{t("export.none")}</p>
              ) : (
                <ul className="space-y-2" aria-label={t("export.title")}>
                  {exports.map((req) => (
                    <li
                      key={req.id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-md border p-3 text-sm"
                    >
                      <span>
                        {formatDate(req.created_at)} —{" "}
                        <strong>{t(`history.status.${req.status}`)}</strong>
                        {req.status === "ready" && req.expires_at && (
                          <span className="ml-2 text-muted-foreground">
                            {t("export.expiresAt", {
                              date: formatDate(req.expires_at),
                            })}
                          </span>
                        )}
                        {req.status === "failed" && req.error && (
                          <span className="ml-2 text-destructive">{req.error}</span>
                        )}
                      </span>
                      {req.status === "ready" && (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => void download(req)}
                          disabled={busy !== null}
                        >
                          {t("export.download")}
                        </Button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>

          <Card aria-labelledby="privacy-erasure-title">
            <CardHeader>
              <CardTitle id="privacy-erasure-title">{t("erasure.title")}</CardTitle>
              <CardDescription>
                {t("erasure.description", { days: data.erasure_grace_days })}
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              {blocked && !scheduled && (
                <Alert variant="destructive">
                  <AlertDescription>
                    {t("erasure.blocked", { reason: blocked.error ?? "" })}
                  </AlertDescription>
                </Alert>
              )}
              {scheduled ? (
                <div className="space-y-2">
                  <p className="text-sm">
                    {t("erasure.scheduled", {
                      date: formatDate(scheduled.scheduled_for),
                    })}
                  </p>
                  <Button
                    variant="outline"
                    onClick={() => void cancelErasure(scheduled)}
                    disabled={busy !== null}
                  >
                    {busy === `cancel-${scheduled.id}`
                      ? t("erasure.cancelling")
                      : t("erasure.cancel")}
                  </Button>
                </div>
              ) : (
                <form className="space-y-3" onSubmit={requestErasure}>
                  <p className="text-sm text-muted-foreground">
                    {t("erasure.lastOwnerNote")}
                  </p>
                  <div className="space-y-1">
                    <label htmlFor="privacy-password" className="text-sm font-medium">
                      {t("erasure.password")}
                    </label>
                    <Input
                      id="privacy-password"
                      type="password"
                      autoComplete="current-password"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                    />
                  </div>
                  <label className="flex items-start gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={confirmed}
                      onChange={(e) => setConfirmed(e.target.checked)}
                    />
                    <span>{t("erasure.confirmLabel")}</span>
                  </label>
                  <Button
                    type="submit"
                    variant="destructive"
                    disabled={busy !== null || !password || !confirmed}
                  >
                    {busy === "erasure" ? t("erasure.requesting") : t("erasure.request")}
                  </Button>
                </form>
              )}
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
