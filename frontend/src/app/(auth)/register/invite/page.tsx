"use client";

/**
 * Accept a team invitation: /register/invite#token=...
 *
 * The token travels in the URL fragment, which the browser never sends to a
 * server (no access logs, no Referer), and is posted to the API in a request
 * body. This path sits under /register so the auth middleware treats it as
 * public: a new person has no account yet.
 */

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { useAuthStore } from "@/lib/store";
import type { User } from "@/types";
import { useTranslations } from "@/hooks/use-translations";
import { acceptInvitation, acceptInvitationNew, previewInvitation } from "@/modules/team/hooks";
import { apiErrorMessage, type InvitationPreview } from "@/modules/team/types";
import { TeamIntlProvider } from "@/modules/team/TeamIntlProvider";

type LoadState =
  | { kind: "loading" }
  | { kind: "missing" }
  | { kind: "invalid" }
  | { kind: "expired" }
  | { kind: "ready"; preview: InvitationPreview };

function readToken(): string | null {
  if (typeof window === "undefined") return null;
  const match = window.location.hash.match(/token=([A-Za-z0-9_-]+)/);
  return match ? match[1] : null;
}

export default function AcceptInvitationPage() {
  return (
    <TeamIntlProvider>
      <AcceptInvitation />
    </TeamIntlProvider>
  );
}

function AcceptInvitation() {
  const t = useTranslations("team");
  const router = useRouter();
  const { isAuthenticated, setTokens, setUser, logout } = useAuthStore();
  const [token, setToken] = React.useState<string | null>(null);
  const [state, setState] = React.useState<LoadState>({ kind: "loading" });
  const [error, setError] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [accepted, setAccepted] = React.useState(false);
  const [name, setName] = React.useState("");
  const [password, setPassword] = React.useState("");

  React.useEffect(() => {
    const found = readToken();
    setToken(found);
    if (!found) {
      setState({ kind: "missing" });
      return;
    }
    previewInvitation(found)
      .then((preview) => setState({ kind: "ready", preview }))
      .catch((err: { response?: { status?: number } }) =>
        setState({ kind: err?.response?.status === 410 ? "expired" : "invalid" })
      );
  }, []);

  const onAcceptExisting = async () => {
    if (!token) return;
    setBusy(true);
    setError(null);
    try {
      await acceptInvitation(token);
      // Every session was revoked when the account changed organization.
      logout();
      setAccepted(true);
    } catch (err) {
      setError(apiErrorMessage(err, t("accept.failed")));
    } finally {
      setBusy(false);
    }
  };

  const onCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!token) return;
    setBusy(true);
    setError(null);
    try {
      const result = await acceptInvitationNew({ token, name: name.trim(), password });
      setTokens(result.tokens.access_token, result.tokens.refresh_token);
      setUser(result.user as unknown as User);
      router.push("/dashboard");
    } catch (err) {
      setError(apiErrorMessage(err, t("accept.failed")));
      setBusy(false);
    }
  };

  if (state.kind !== "ready") {
    const message =
      state.kind === "loading"
        ? t("accept.loading")
        : state.kind === "missing"
          ? t("accept.missingToken")
          : state.kind === "expired"
            ? t("accept.expired")
            : t("accept.invalid");
    return (
      <Card className="w-full max-w-md mx-auto px-4 sm:px-6">
        <CardContent className="pt-6">
          <p role={state.kind === "loading" ? "status" : "alert"} className="text-sm text-center">
            {message}
          </p>
        </CardContent>
      </Card>
    );
  }

  const { preview } = state;
  const role = t(`roles.${preview.role}`);

  return (
    <Card className="w-full max-w-md mx-auto px-4 sm:px-6">
      <CardHeader className="text-center px-4 sm:px-6">
        <CardTitle className="text-xl sm:text-2xl">{t("accept.title", { org: preview.org_name })}</CardTitle>
        <CardDescription>{t("accept.description", { org: preview.org_name, role })}</CardDescription>
        <p className="text-sm text-muted-foreground">{t("accept.invitedAs", { email: preview.email })}</p>
      </CardHeader>

      <CardContent className="space-y-4 px-4 sm:px-6">
        {error && (
          <Alert variant="destructive">
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        )}

        {accepted ? (
          <p role="status" className="text-sm">
            {t("accept.accepted")}
          </p>
        ) : preview.account_exists ? (
          isAuthenticated ? (
            <p className="text-sm">{t("accept.signedInAs", { org: preview.org_name })}</p>
          ) : (
            <p className="text-sm">{t("accept.existingAccount", { email: preview.email })}</p>
          )
        ) : (
          <form id="accept-invite-form" onSubmit={onCreate} className="space-y-3">
            <div className="space-y-1">
              <Label htmlFor="invite-name">{t("accept.name")}</Label>
              <Input id="invite-name" required value={name} onChange={(e) => setName(e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label htmlFor="invite-password">{t("accept.password")}</Label>
              <Input
                id="invite-password"
                type="password"
                required
                minLength={8}
                autoComplete="new-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
              <p className="text-xs text-muted-foreground">{t("accept.passwordHint")}</p>
            </div>
          </form>
        )}
      </CardContent>

      <CardFooter className="flex flex-col gap-3 px-4 sm:px-6">
        {accepted || (preview.account_exists && !isAuthenticated) ? (
          <Button asChild className="w-full min-h-[44px]">
            <Link href="/login">{t("accept.signIn")}</Link>
          </Button>
        ) : preview.account_exists ? (
          <Button className="w-full min-h-[44px]" disabled={busy} onClick={onAcceptExisting}>
            {busy ? t("accept.accepting") : t("accept.acceptButton")}
          </Button>
        ) : (
          <Button type="submit" form="accept-invite-form" className="w-full min-h-[44px]" disabled={busy}>
            {busy ? t("accept.creating") : t("accept.createButton")}
          </Button>
        )}
      </CardFooter>
    </Card>
  );
}
