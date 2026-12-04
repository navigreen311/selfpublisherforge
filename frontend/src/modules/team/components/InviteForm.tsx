"use client";

import * as React from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useTranslations } from "@/hooks/use-translations";
import { useInviteMember } from "../hooks";
import { apiErrorMessage, grantableRoles, type TeamRole } from "../types";

export function InviteForm({ currentRole }: { currentRole: TeamRole }) {
  const t = useTranslations("team");
  const invite = useInviteMember();
  const [email, setEmail] = React.useState("");
  const [role, setRole] = React.useState<TeamRole>("writer");

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const result = await invite.mutateAsync({ email: email.trim(), role });
      if (result.email_sent === false) {
        toast.warning(t("invite.notEmailed"));
      } else {
        toast.success(t("invite.sent", { email: result.email }));
      }
      setEmail("");
    } catch (error) {
      toast.error(apiErrorMessage(error, t("invite.failed")));
    }
  };

  return (
    <form onSubmit={onSubmit} className="flex flex-col gap-3 sm:flex-row sm:items-end">
      <div className="flex-1 space-y-1">
        <Label htmlFor="team-invite-email">{t("invite.email")}</Label>
        <Input
          id="team-invite-email"
          type="email"
          required
          value={email}
          placeholder={t("invite.emailPlaceholder")}
          onChange={(e) => setEmail(e.target.value)}
        />
      </div>
      <div className="space-y-1">
        <Label htmlFor="team-invite-role">{t("invite.role")}</Label>
        <select
          id="team-invite-role"
          value={role}
          onChange={(e) => setRole(e.target.value as TeamRole)}
          className="block h-10 rounded-md border border-input bg-background px-3 text-sm"
        >
          {grantableRoles(currentRole).map((r) => (
            <option key={r} value={r}>
              {t(`roles.${r}`)}
            </option>
          ))}
        </select>
      </div>
      <Button type="submit" disabled={invite.isPending || !email.trim()} className="min-h-[40px]">
        {invite.isPending ? t("invite.sending") : t("invite.submit")}
      </Button>
    </form>
  );
}
