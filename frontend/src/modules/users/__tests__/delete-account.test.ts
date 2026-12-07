import { renderHook, act } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";

const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({
  api: { post: (...args: unknown[]) => mockPost(...args) },
}));

import { useDeleteAccount } from "../hooks";

function wrapper({ children }: { children: React.ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  return React.createElement(QueryClientProvider, { client: qc }, children);
}

describe("useDeleteAccount (P-24B: dead /users/me/delete -> privacy erasure)", () => {
  beforeEach(() => mockPost.mockReset());

  it("schedules erasure through POST /api/v1/privacy/erasure with the password and confirm=true", async () => {
    mockPost.mockResolvedValueOnce({ data: { id: "req-1", scheduled_for: "2026-12-21T00:00:00Z" } });
    const { result } = renderHook(() => useDeleteAccount(), { wrapper });

    let returned: unknown;
    await act(async () => {
      returned = await result.current.mutateAsync("hunter2");
    });

    expect(mockPost).toHaveBeenCalledTimes(1);
    expect(mockPost).toHaveBeenCalledWith("/api/v1/privacy/erasure", { password: "hunter2", confirm: true });
    expect(returned).toEqual({ id: "req-1", scheduled_for: "2026-12-21T00:00:00Z" });
  });

  it("never calls the route the backend does not serve", async () => {
    mockPost.mockResolvedValueOnce({ data: { id: "req-2", scheduled_for: null } });
    const { result } = renderHook(() => useDeleteAccount(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync("pw");
    });
    expect(mockPost.mock.calls.map((c) => c[0])).not.toContain("/api/v1/users/me/delete");
  });
});
