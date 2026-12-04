"use client";

import { Loader2, OctagonX } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useTranslations } from "@/hooks/use-translations";
import { useAuthStore } from "@/lib/store";
import { useEmergencyStopStatus, useResumeAgents } from "@/modules/agents/hooks";

/** Roles that may resume agents after an emergency stop (the API enforces the same). */
const RESUME_ROLES = new Set(["owner", "admin"]);

/**
 * Shows that the org's agent emergency stop is on, and lets an owner or admin
 * turn it off. Renders nothing while the stop is off (or its status is unknown).
 */
export function EmergencyStopBanner() {
  const t = useTranslations("agents");
  const { data: status } = useEmergencyStopStatus();
  const resume = useResumeAgents();
  const role = useAuthStore((state) => state.user?.role);

  if (!status?.emergency_stop_active) {
    return null;
  }

  const canResume = role !== undefined && RESUME_ROLES.has(role);
  const since = status.stopped_at ? new Date(status.stopped_at).toLocaleString() : null;

  return (
    <div
      role="alert"
      aria-live="assertive"
      data-testid="emergency-stop-banner"
      className="flex flex-col gap-3 rounded-lg border border-red-300 bg-red-50 p-4 text-sm text-red-800 sm:flex-row sm:items-center sm:justify-between dark:border-red-900 dark:bg-red-950 dark:text-red-200"
    >
      <div className="flex items-start gap-3">
        <OctagonX className="mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
        <div className="space-y-1">
          <p className="font-semibold">{t("emergencyStopActiveTitle")}</p>
          {since && <p>{t("emergencyStopActiveSince", { time: since })}</p>}
          <p>{t("emergencyStopActiveBody")}</p>
          {resume.isError && <p className="font-medium">{t("resumeFailed")}</p>}
        </div>
      </div>
      {canResume ? (
        <Button
          variant="outline"
          size="sm"
          onClick={() => resume.mutate()}
          disabled={resume.isPending}
          aria-label={t("resumeAgentsLabel")}
          className="shrink-0"
        >
          {resume.isPending && <Loader2 className="mr-2 h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
          {resume.isPending ? t("resuming") : t("resumeAgents")}
        </Button>
      ) : (
        <p className="shrink-0 italic">{t("resumeAskAdmin")}</p>
      )}
    </div>
  );
}
