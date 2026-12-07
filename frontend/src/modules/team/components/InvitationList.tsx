"use client";

import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { useTranslations } from "@/hooks/use-translations";
import { useResendInvitation, useRevokeInvitation } from "../hooks";
import { apiErrorMessage, type TeamInvitation } from "../types";

export function InvitationList({ invitations }: { invitations: TeamInvitation[] }) {
  const t = useTranslations("team");
  const resend = useResendInvitation();
  const revoke = useRevokeInvitation();

  const run = async (action: () => Promise<unknown>, success: string) => {
    try {
      await action();
      toast.success(success);
    } catch (error) {
      toast.error(apiErrorMessage(error, t("invitations.failed")));
    }
  };

  if (invitations.length === 0) {
    return <p className="text-sm text-muted-foreground">{t("invitations.empty")}</p>;
  }

  return (
    <ul className="divide-y">
      {invitations.map((inv) => (
        <li key={inv.id} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <p className="font-medium">{inv.email}</p>
            <p className="text-xs text-muted-foreground">
              {t(`roles.${inv.role}`)} ·{" "}
              {inv.status === "expired"
                ? t("invitations.expired")
                : t("invitations.expires", { date: new Date(inv.expires_at).toLocaleDateString() })}
            </p>
          </div>
          <div className="flex gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={resend.isPending}
              onClick={() => run(() => resend.mutateAsync(inv.id), t("invitations.resent"))}
            >
              {t("invitations.resend")}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              disabled={revoke.isPending}
              onClick={() => run(() => revoke.mutateAsync(inv.id), t("invitations.revoked"))}
            >
              {t("invitations.revoke")}
            </Button>
          </div>
        </li>
      ))}
    </ul>
  );
}
