/**
 * P-24B: sign-in lands on the user's saved default landing page, and social
 * sign-in only ever calls the two provider routes the backend serves.
 */
import { renderHook, act } from "@testing-library/react";

const mockPush = jest.fn();
jest.mock("next/navigation", () => ({
  useRouter: () => ({ push: mockPush, replace: jest.fn() }),
}));

jest.mock("@/lib/store", () => ({
  useAuthStore: jest.fn(() => ({
    user: null,
    isAuthenticated: false,
    isLoading: false,
    setUser: jest.fn(),
    setTokens: jest.fn(),
    setLoading: jest.fn(),
    logout: jest.fn(),
  })),
}));

const mockApiPost = jest.fn();
const mockApiGet = jest.fn();
jest.mock("@/lib/api", () => ({
  api: {
    post: (...args: unknown[]) => mockApiPost(...args),
    get: (...args: unknown[]) => mockApiGet(...args),
  },
}));

import { useAuth, resolveLandingPage, isOAuthProvider } from "../use-auth";

const loginResponse = {
  data: {
    tokens: { access_token: "at", refresh_token: "rt" },
    user: { id: "u1", email: "a@b.c", name: "A" },
  },
};

describe("login landing page from preferences", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("navigates to the saved default landing page after login", async () => {
    mockApiPost.mockResolvedValueOnce(loginResponse);
    mockApiGet.mockResolvedValueOnce({ data: { default_landing_page: "/projects" } });
    const { result } = renderHook(() => useAuth());

    await act(async () => {
      await result.current.login({ email: "a@b.c", password: "pw" });
    });

    expect(mockApiGet).toHaveBeenCalledWith("/api/v1/preferences");
    expect(mockPush).toHaveBeenCalledWith("/projects");
    expect(mockPush).not.toHaveBeenCalledWith("/dashboard");
  });

  it("falls back to /dashboard when preferences cannot be read", async () => {
    mockApiPost.mockResolvedValueOnce(loginResponse);
    mockApiGet.mockRejectedValueOnce(new Error("503"));
    const { result } = renderHook(() => useAuth());

    await act(async () => {
      await result.current.login({ email: "a@b.c", password: "pw" });
    });

    expect(mockPush).toHaveBeenCalledWith("/dashboard");
  });

  it.each(["//evil.example/x", "https://evil.example", "javascript:alert(1)", "", 42, null])(
    "refuses an off-site or malformed landing page (%p)",
    async (page) => {
      mockApiGet.mockResolvedValueOnce({ data: { default_landing_page: page } });
      await expect(resolveLandingPage()).resolves.toBe("/dashboard");
    }
  );
});

describe("social sign-in provider routes", () => {
  beforeEach(() => jest.clearAllMocks());

  it("knows exactly the providers the backend serves", () => {
    expect(isOAuthProvider("google")).toBe(true);
    expect(isOAuthProvider("github")).toBe(true);
    expect(isOAuthProvider("facebook")).toBe(false);
    expect(isOAuthProvider("toString")).toBe(false);
  });

  it("refuses a callback for an unknown provider without calling the API", async () => {
    const { result } = renderHook(() => useAuth());
    await expect(result.current.handleOAuthCallback("evil/../../admin", "c", "s")).rejects.toThrow(
      "Unsupported sign-in provider"
    );
    expect(mockApiGet).not.toHaveBeenCalled();
  });

  it("lands on the saved landing page after a social sign-in", async () => {
    mockApiGet
      .mockResolvedValueOnce(loginResponse)
      .mockResolvedValueOnce({ data: { default_landing_page: "/writing" } });
    const { result } = renderHook(() => useAuth());

    await act(async () => {
      await result.current.handleOAuthCallback("github", "code", "state");
    });

    expect(mockApiGet).toHaveBeenNthCalledWith(1, "/api/v1/auth/oauth/github/callback", {
      params: { code: "code", state: "state" },
    });
    expect(mockPush).toHaveBeenCalledWith("/writing");
  });
});
