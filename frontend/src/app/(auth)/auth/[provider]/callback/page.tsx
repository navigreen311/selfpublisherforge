"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import {
  OAuthCallbackContent,
  OAuthCallbackFallback,
} from "../../../oauth/callback/oauth-callback-content";

/**
 * /auth/{provider}/callback: the redirect URI documented in
 * backend/.env.example (GOOGLE_REDIRECT_URI, GITHUB_REDIRECT_URI).
 */
export default function ProviderOAuthCallbackPage() {
  const params = useParams<{ provider: string }>();
  return (
    <React.Suspense fallback={<OAuthCallbackFallback />}>
      <OAuthCallbackContent provider={params?.provider} />
    </React.Suspense>
  );
}
