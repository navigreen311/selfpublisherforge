"use client";

import * as React from "react";
import { OAuthCallbackContent, OAuthCallbackFallback } from "./oauth-callback-content";

/** /oauth/callback: the provider comes from ?provider= or the sign-in in progress. */
export default function OAuthCallbackPage() {
  return (
    <React.Suspense fallback={<OAuthCallbackFallback />}>
      <OAuthCallbackContent />
    </React.Suspense>
  );
}
