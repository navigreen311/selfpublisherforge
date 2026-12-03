import React from "react";
import { render, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";

// /auth/{provider}/callback is the redirect URI documented in
// backend/.env.example; the provider comes from the path (P-01).

const mockHandleOAuthCallback = jest.fn();
let mockSearchParamsMap: Record<string, string> = {};

jest.mock("next/navigation", () => ({
  useRouter: () => ({ push: jest.fn(), replace: jest.fn(), prefetch: jest.fn(), back: jest.fn() }),
  useSearchParams: () => ({ get: (key: string) => mockSearchParamsMap[key] || null }),
  useParams: () => ({ provider: "github" }),
}));

jest.mock("@/hooks/use-auth", () => ({
  OAUTH_PROVIDER_KEY: "spf_oauth_provider",
  useAuth: () => ({ handleOAuthCallback: mockHandleOAuthCallback }),
}));

import ProviderOAuthCallbackPage from "../page";

describe("ProviderOAuthCallbackPage", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockHandleOAuthCallback.mockResolvedValue(undefined);
  });

  it("completes sign-in for the provider named in the path, with code and state", async () => {
    mockSearchParamsMap = { code: "the-code", state: "the-state" };
    render(<ProviderOAuthCallbackPage />);
    await waitFor(() => {
      expect(mockHandleOAuthCallback).toHaveBeenCalledWith("github", "the-code", "the-state");
    });
  });
});
