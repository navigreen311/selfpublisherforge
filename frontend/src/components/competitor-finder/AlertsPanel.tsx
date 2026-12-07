"use client";

import { useTranslations } from "@/hooks/use-translations";
import {
  useCompetitorAlerts,
  useAlertHistory,
  useDeleteAlert,
  useUpdateAlert,
} from "@/modules/competitors/hooks";
import type { CompetitorAlert } from "@/modules/competitors/hooks";
import { AlertHistory } from "./AlertHistory";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { Bell, Check, EyeOff, X } from "lucide-react";

// ---------------------------------------------------------------------------
// Alerts are stored events: the backend's periodic competitor check writes one
// when a tracked book's price, rank, reviews or rating changes. Here they can be
// marked read, dismissed or deleted. There are no user-defined alert rules:
// nothing on the server would evaluate them.
// ---------------------------------------------------------------------------

const SEVERITY_STYLE: Record<string, string> = {
  info: "bg-blue-100 text-blue-700 dark:bg-blue-900 dark:text-blue-300",
  warning: "bg-amber-100 text-amber-700 dark:bg-amber-900 dark:text-amber-300",
  critical: "bg-red-100 text-red-700 dark:bg-red-900 dark:text-red-300",
};

export function AlertsPanel() {
  const t = useTranslations("competitors");

  const { data: alerts = [], isLoading: alertsLoading } = useCompetitorAlerts();
  const { data: historyData, isLoading: historyLoading } = useAlertHistory();
  const deleteMutation = useDeleteAlert();
  const updateMutation = useUpdateAlert();

  function markRead(alert: CompetitorAlert) {
    updateMutation.mutate({ id: alert.id, updates: { read: true } });
  }

  function dismiss(alert: CompetitorAlert) {
    updateMutation.mutate({ id: alert.id, updates: { dismissed: true } });
  }

  const unread = alerts.filter((a) => !a.read).length;
  const historyEvents = historyData?.events ?? [];

  return (
    <div className="space-y-8">
      <div>
        <h2 className="text-lg font-semibold">{t("alerts.title")}</h2>
        <p className="text-sm text-muted-foreground">{t("alerts.subtitle")}</p>
      </div>

      <section className="space-y-3">
        <h3 className="text-sm font-semibold">
          {t("alerts.activeAlerts")}
          {alerts.length > 0 && (
            <span className="ml-2 text-muted-foreground font-normal">
              {t("alerts.unreadCount", { count: unread, total: alerts.length })}
            </span>
          )}
        </h3>

        {alertsLoading ? (
          <div className="space-y-2">
            {[...Array(3)].map((_, i) => (
              <Skeleton key={i} className="h-20" />
            ))}
          </div>
        ) : alerts.length === 0 ? (
          <div className="rounded-lg border bg-card p-8 text-center text-muted-foreground">
            {t("alerts.noAlerts")}
          </div>
        ) : (
          <div className="space-y-2">
            {alerts.map((alert) => (
              <div
                key={alert.id}
                data-testid="competitor-alert"
                className={`rounded-lg border p-4 transition-colors ${
                  alert.read ? "bg-card" : "border-blue-200 bg-blue-50 dark:border-blue-800 dark:bg-blue-950"
                }`}
              >
                <div className="flex items-center gap-3">
                  <Bell className="h-4 w-4 flex-shrink-0 text-muted-foreground" />
                  <span className="font-medium text-sm truncate">{alert.title}</span>
                  <Badge variant="outline" className={SEVERITY_STYLE[alert.severity] ?? ""}>
                    {alert.severity}
                  </Badge>

                  <div className="ml-auto flex items-center gap-1">
                    {!alert.read && (
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => markRead(alert)}
                        disabled={updateMutation.isPending}
                      >
                        <Check className="h-3.5 w-3.5" />
                        <span className="sr-only">{t("alerts.markRead")}</span>
                      </Button>
                    )}
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => dismiss(alert)}
                      disabled={updateMutation.isPending}
                    >
                      <EyeOff className="h-3.5 w-3.5" />
                      <span className="sr-only">{t("alerts.dismiss")}</span>
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      className="text-destructive hover:text-destructive"
                      onClick={() => deleteMutation.mutate(alert.id)}
                      disabled={deleteMutation.isPending}
                    >
                      <X className="h-3.5 w-3.5" />
                      <span className="sr-only">{t("alerts.delete")}</span>
                    </Button>
                  </div>
                </div>

                {alert.description && (
                  <p className="mt-1.5 text-sm text-muted-foreground pl-7">{alert.description}</p>
                )}
                <p className="mt-1 text-xs text-muted-foreground pl-7">
                  {new Date(alert.created_at).toLocaleString()}
                </p>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="space-y-3">
        {historyLoading ? (
          <div className="space-y-2">
            {[...Array(2)].map((_, i) => (
              <Skeleton key={i} className="h-14" />
            ))}
          </div>
        ) : (
          <AlertHistory events={historyEvents} />
        )}
      </section>
    </div>
  );
}
