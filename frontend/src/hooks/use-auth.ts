"use client";

import { useCallback } from "react";
import { useRouter } from "next/navigation";
import { useAuthStore } from "@/lib/store";
import { api } from "@/lib/api";
import type { User } from "@/types";

export type OAuthProvider = "google" | "github";

/** sessionStorage key holding the provider of an OAuth sign-in in progress. */
export const OAUTH_PROVIDER_KEY = "spf_oauth_provider";

interface LoginCredentials {
  email: string;
  password: string;
  mfaCode?: string;
  rememberMe?: boolean;
}

interface RegisterData {
  name: string;
  email: string;
  password: string;
  orgName?: string;
  planTier?: string;
}

export function useAuth() {
  const router = useRouter();
  const {
    user,
    isAuthenticated,
    isLoading,
    setUser,
    setTokens,
    setLoading,
    logout: storeLogout,
  } = useAuthStore();

  const login = useCallback(
    async (credentials: LoginCredentials) => {
      setLoading(true);
      try {
        const response = await api.post("/api/v1/auth/login", {
          email: credentials.email,
          password: credentials.password,
          mfa_code: credentials.mfaCode,
        });
        if (response.data?.mfa_required) {
          // Password accepted; the account has MFA. The login page shows the
          // code field on this message and resubmits with the code.
          throw new Error("MFA code required");
        }
        const { tokens, user: userData } = response.data;
        setTokens(tokens.access_token, tokens.refresh_token);
        setUser(userData as User);
        router.push("/dashboard");
      } catch (error) {
        setLoading(false);
        throw error;
      }
      setLoading(false);
    },
    [router, setUser, setTokens, setLoading]
  );

  const register = useCallback(
    async (data: RegisterData) => {
      setLoading(true);
      try {
        const response = await api.post("/api/v1/auth/register", {
          name: data.name,
          email: data.email,
          password: data.password,
          org_name: data.orgName,
          plan_tier: data.planTier,
        });
        const { tokens, user: userData } = response.data;
        setTokens(tokens.access_token, tokens.refresh_token);
        setUser(userData as User);
        router.push("/onboarding");
      } catch (error) {
        setLoading(false);
        throw error;
      }
      setLoading(false);
    },
    [router, setUser, setTokens, setLoading]
  );

  const logout = useCallback(() => {
    storeLogout();
    router.push("/login");
  }, [storeLogout, router]);

  /**
   * Social sign-in, step 1. GET /auth/oauth/{provider} returns JSON
   * ({ authorization_url, provider }) and stores a one-time CSRF state in
   * Redis; the browser then goes to the provider. The provider name is kept
   * in sessionStorage so the callback page knows which callback route to
   * call. (This used to navigate the browser to the JSON endpoint itself.)
   */
  const startOAuth = useCallback(async (provider: OAuthProvider) => {
    const response = await api.get<{ authorization_url: string; provider: string }>(
      `/api/v1/auth/oauth/${provider}`
    );
    try {
      window.sessionStorage.setItem(OAUTH_PROVIDER_KEY, provider);
    } catch {
      // Storage blocked: the callback page falls back to the URL.
    }
    window.location.assign(response.data.authorization_url);
  }, []);

  const loginWithGoogle = useCallback(() => startOAuth("google"), [startOAuth]);

  const loginWithGitHub = useCallback(() => startOAuth("github"), [startOAuth]);

  /**
   * Social sign-in, step 2. The provider redirected back with ?code&state;
   * the backend callback is a GET that validates the state and returns the
   * same { user, tokens } as password login. (This used to POST the code to
   * a GET-only route, without the state, so it always failed.)
   */
  const handleOAuthCallback = useCallback(
    async (provider: string, code: string, state: string) => {
      setLoading(true);
      try {
        const response = await api.get(`/api/v1/auth/oauth/${provider}/callback`, {
          params: { code, state },
        });
        const { tokens, user: userData } = response.data;
        setTokens(tokens.access_token, tokens.refresh_token);
        setUser(userData as User);
        try {
          window.sessionStorage.removeItem(OAUTH_PROVIDER_KEY);
        } catch {
          // ignore
        }
        router.push("/dashboard");
      } catch (error) {
        setLoading(false);
        throw error;
      }
      setLoading(false);
    },
    [router, setUser, setTokens, setLoading]
  );

  const checkAuth = useCallback(async () => {
    setLoading(true);
    try {
      const token = localStorage.getItem("access_token");
      if (!token) {
        setLoading(false);
        return;
      }
      const response = await api.get("/api/v1/users/me");
      setUser(response.data as User);
    } catch {
      storeLogout();
    }
    setLoading(false);
  }, [setUser, setLoading, storeLogout]);

  return {
    user,
    isAuthenticated,
    isLoading,
    login,
    register,
    logout,
    checkAuth,
    loginWithGoogle,
    loginWithGitHub,
    handleOAuthCallback,
  };
}
