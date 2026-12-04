"use client";

import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { useTranslations } from "@/hooks/use-translations";
import { useChangeMemberRole, useRemoveMember } from "../hooks";
import {
  apiErrorMessage,
  canActOn,
  grantableRoles,
  type TeamMember,
  type TeamRole,
} from "../types";

interface MembersTableProps {
  members: TeamMember[];
  currentUserId: string;
  currentRole: TeamRole;
  canManage: boolean;
}

export function MembersTable({ members, currentUserId, currentRole, canManage }: MembersTableProps) {
  const t = useTranslations("team");
  const changeRole = useChangeMemberRole();
  const removeMember = useRemoveMember();
  const [confirming, setConfirming] = useState<string | null>(null);
  const grantable = grantableRoles(currentRole);

  const onRoleChange = async (member: TeamMember, role: TeamRole) => {
    try {
      await changeRole.mutateAsync({ userId: member.user_id, role });
      toast.success(t("members.roleUpdated"));
    } catch (error) {
      toast.error(apiErrorMessage(error, t("members.roleChangeFailed")));
    }
  };

  const onRemove = async (member: TeamMember) => {
    try {
      await removeMember.mutateAsync(member.user_id);
      toast.success(t("members.removed", { name: member.name }));
    } catch (error) {
      toast.error(apiErrorMessage(error, t("members.removeFailed")));
    } finally {
      setConfirming(null);
    }
  };

  if (members.length === 0) {
    return <p className="text-sm text-muted-foreground">{t("members.empty")}</p>;
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b text-left text-muted-foreground">
            <th scope="col" className="pb-2 pr-4 font-medium">{t("members.name")}</th>
            <th scope="col" className="pb-2 pr-4 font-medium">{t("members.email")}</th>
            <th scope="col" className="pb-2 pr-4 font-medium">{t("members.role")}</th>
            <th scope="col" className="pb-2 pr-4 font-medium">{t("members.joined")}</th>
            {canManage && (
              <th scope="col" className="pb-2 font-medium">{t("members.actions")}</th>
            )}
          </tr>
        </thead>
        <tbody>
          {members.map((member) => {
            const isSelf = member.user_id === currentUserId;
            const manageable = canManage && !isSelf && canActOn(currentRole, member.role);
            return (
              <tr key={member.user_id} className="border-b last:border-0">
                <td className="py-3 pr-4">
                  <span className="font-medium">{member.name}</span>
                  {isSelf && <span className="ml-2 text-xs text-muted-foreground">{t("members.you")}</span>}
                </td>
                <td className="py-3 pr-4 text-muted-foreground">{member.email}</td>
                <td className="py-3 pr-4">
                  {manageable ? (
                    <select
                      aria-label={t("members.roleLabel", { name: member.name })}
                      value={member.role}
                      disabled={changeRole.isPending}
                      onChange={(e) => onRoleChange(member, e.target.value as TeamRole)}
                      className="rounded border border-input bg-background px-2 py-1 text-sm"
                    >
                      {grantable.map((role) => (
                        <option key={role} value={role}>
                          {t(`roles.${role}`)}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <span className="inline-block rounded-full bg-muted px-2 py-0.5 text-xs">
                      {t(`roles.${member.role}`)}
                    </span>
                  )}
                </td>
                <td className="py-3 pr-4 text-muted-foreground">
                  {new Date(member.joined_at).toLocaleDateString()}
                </td>
                {canManage && (
                  <td className="py-3">
                    {manageable &&
                      (confirming === member.user_id ? (
                        <div className="flex flex-wrap items-center gap-2" role="group">
                          <span className="text-xs">{t("members.confirmRemove", { name: member.name })}</span>
                          <Button
                            size="sm"
                            variant="destructive"
                            disabled={removeMember.isPending}
                            onClick={() => onRemove(member)}
                          >
                            {t("members.confirm")}
                          </Button>
                          <Button size="sm" variant="ghost" onClick={() => setConfirming(null)}>
                            {t("members.cancel")}
                          </Button>
                        </div>
                      ) : (
                        <Button size="sm" variant="ghost" onClick={() => setConfirming(member.user_id)}>
                          {t("members.remove")}
                        </Button>
                      ))}
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
