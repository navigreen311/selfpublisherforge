"use client";

import * as React from "react";
import { useSearchParams, useRouter } from "next/navigation";
import { Loader2 } from "lucide-react";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { useAuth, OAUTH_PROVIDER_KEY } from "@/hooks/use-auth";

const PROVIDERS = new Set(["google", "github"]);

function storedProvider(): string | null {
  try {
    return window.sessionStorage.getItem(OAUTH_PROVIDER_KEY);
  } catch {
    return null;
  }
}

function errorMessage(err: unknown): string {
  if (typeof err === "object" && err !== null && "response" in err) {
    const data = (
      err as {
        response?: { data?: { detail?: string; message?: string; error?: { message?: string } } };
      }
    ).response?.data;
    const message = data?.error?.message || data?.message || data?.detail;
    if (message) return message;
  }
  return err instanceof Error ? err.message : "Authentication failed. Please try again.";
}

/**
 * Completes a social sign-in. The provider redirects here with ?code&state.
 * The provider is known from the route (/auth/{provider}/callback), a
 * ?provider= parameter, or the sessionStorage entry use-auth wrote when the
 * sign-in started (/oauth/callback). The state is passed through untouched:
 * the backend checks it against the one-time value it stored in Redis.
 */
export function OAuthCallbackContent({ provider: providerFromPath }: { provider?: string }) {
  const searchParams = useSearchParams();
  const router = useRouter();
  const { handleOAuthCallback } = useAuth();
  const [error, setError] = React.useState("");
  const [isProcessing, setIsProcessing] = React.useState(true);
  const hasRun = React.useRef(false);

  React.useEffect(() => {
    if (hasRun.current) return;
    hasRun.current = true;

    const fail = (message: string) => {
      setError(message);
      setIsProcessing(false);
    };

    const providerError = searchParams.get("error");
    if (providerError) {
      fail(
        searchParams.get("error_description") ||
          "Sign-in was cancelled or refused by the provider. Please try again."
      );
      return;
    }

    const code = searchParams.get("code");
    const state = searchParams.get("state");
    const provider = providerFromPath || searchParams.get("provider") || storedProvider();

    if (!code) {
      fail("No authorization code received. Please try again.");
      return;
    }
    if (!state) {
      fail("The sign-in response is missing its security state. Please start again.");
      return;
    }
    if (!provider || !PROVIDERS.has(provider)) {
      fail("Could not determine the OAuth provider. Please try again.");
      return;
    }

    handleOAuthCallback(provider, code, state).catch((err: unknown) => {
      fail(errorMessage(err));
    });
  }, [searchParams, handleOAuthCallback, providerFromPath]);

  if (isProcessing && !error) {
    return (
      <Card className="w-full max-w-md">
        <CardHeader className="text-center">
          <CardTitle className="text-2xl">Signing you in</CardTitle>
          <CardDescription>
            Please wait while we complete authentication...
          </CardDescription>
        </CardHeader>
        <CardContent className="flex justify-center py-8">
          <Loader2 className="h-8 w-8 animate-spin text-primary" />
        </CardContent>
      </Card>
    );
  }

  return (
    <Card className="w-full max-w-md">
      <CardHeader className="text-center">
        <CardTitle className="text-2xl">Authentication failed</CardTitle>
        <CardDescription>
          Something went wrong during sign in
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
        <Button
          className="w-full"
          onClick={() => router.push("/login")}
        >
          Back to login
        </Button>
      </CardContent>
    </Card>
  );
}

export function OAuthCallbackFallback() {
  return (
    <Card className="w-full max-w-md">
      <CardContent className="flex justify-center py-8">
        <Loader2 className="h-8 w-8 animate-spin text-primary" />
      </CardContent>
    </Card>
  );
}
