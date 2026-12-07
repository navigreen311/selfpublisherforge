import { renderHook, act } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";

const mockPatch = jest.fn();
const mockPut = jest.fn();
jest.mock("@/lib/api", () => ({
  api: {
    patch: (...args: unknown[]) => mockPatch(...args),
    put: (...args: unknown[]) => mockPut(...args),
  },
}));

import { useUpdatePreferences } from "../hooks";

function wrapper({ children }: { children: React.ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  return React.createElement(QueryClientProvider, { client: qc }, children);
}

describe("notification preferences update (P-24B)", () => {
  it("uses PATCH /api/v1/notifications/preferences, the method the backend serves", async () => {
    mockPatch.mockResolvedValueOnce({ data: [] });
    const { result } = renderHook(() => useUpdatePreferences(), { wrapper });
    const update = { preferences: [{ event_type: "launch", channel: "email", enabled: false }] };

    await act(async () => {
      await result.current.mutateAsync(update as never);
    });

    expect(mockPatch).toHaveBeenCalledWith("/api/v1/notifications/preferences", update);
    expect(mockPut).not.toHaveBeenCalled();
  });
});
