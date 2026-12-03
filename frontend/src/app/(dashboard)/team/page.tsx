"use client";

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { useTranslations } from "@/hooks/use-translations";
import { useTeamInvitations, useTeamMembers } from "@/modules/team/hooks";
import { MembersTable } from "@/modules/team/components/MembersTable";
import { InviteForm } from "@/modules/team/components/InviteForm";
import { InvitationList } from "@/modules/team/components/InvitationList";
import { TeamIntlProvider } from "@/modules/team/TeamIntlProvider";

export default function TeamPage() {
  return (
    <TeamIntlProvider>
      <TeamPageContent />
    </TeamIntlProvider>
  );
}

function TeamPageContent() {
  const t = useTranslations("team");
  const members = useTeamMembers();
  const canManage = members.data?.can_manage ?? false;
  const invitations = useTeamInvitations(canManage);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">{t("title")}</h1>
        <p className="text-muted-foreground">{t("description")}</p>
      </div>

      {members.isError && (
        <Alert variant="destructive">
          <AlertDescription>{t("loadError")}</AlertDescription>
        </Alert>
      )}

      {members.isLoading && (
        <div className="animate-pulse space-y-3" aria-busy="true">
          {[1, 2, 3].map((i) => (
            <div key={i} className="h-12 rounded bg-muted" />
          ))}
        </div>
      )}

      {members.data && (
        <>
          {canManage ? (
            <Card>
              <CardHeader>
                <CardTitle>{t("invite.heading")}</CardTitle>
              </CardHeader>
              <CardContent>
                <InviteForm currentRole={members.data.current_role} />
              </CardContent>
            </Card>
          ) : (
            <p className="text-sm text-muted-foreground">{t("readOnly")}</p>
          )}

          <Card>
            <CardHeader>
              <CardTitle>{t("members.heading")}</CardTitle>
              <CardDescription>{t("members.count", { count: members.data.total })}</CardDescription>
            </CardHeader>
            <CardContent>
              <MembersTable
                members={members.data.members}
                currentUserId={members.data.current_user_id}
                currentRole={members.data.current_role}
                canManage={canManage}
              />
            </CardContent>
          </Card>

          {canManage && (
            <Card>
              <CardHeader>
                <CardTitle>{t("invitations.heading")}</CardTitle>
              </CardHeader>
              <CardContent>
                <InvitationList invitations={invitations.data?.invitations ?? []} />
              </CardContent>
            </Card>
          )}
        </>
      )}
    </div>
  );
}
