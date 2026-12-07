import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";

const mockGet = jest.fn();

jest.mock("@/lib/api", () => ({
  api: { get: (...args: unknown[]) => mockGet(...args) },
}));

import { useAuditLog } from "../hooks";

function wrapper({ children }: { children: React.ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return React.createElement(QueryClientProvider, { client: qc }, children);
}

describe("useAuditLog", () => {
  it("reads the platform audit log from /admin/activity and pages it", async () => {
    mockGet.mockResolvedValue({
      data: {
        total: 45,
        activities: [
          {
            id: "a1",
            user_id: "u1",
            user_name: "Org B Owner",
            user_email: "owner@org-b.test",
            org_id: "o1",
            action: "auth.login",
            resource_type: "user_session",
            resource_id: "s1",
            details: null,
            ip_address: "10.0.0.1",
            created_at: "2026-12-03T10:00:00Z",
          },
        ],
      },
    });

    const { result } = renderHook(
      () => useAuditLog({ action: "auth.", start_date: "2026-12-01", user_id: "u1" }, 2, 20),
      { wrapper }
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(mockGet).toHaveBeenCalledWith("/api/v1/admin/activity", {
      params: { limit: 20, offset: 20, action: "auth.", from_date: "2026-12-01", actor_user_id: "u1" },
    });
    expect(result.current.data?.total_pages).toBe(3);
    expect(result.current.data?.items[0]).toMatchObject({
      action: "auth.login",
      user_email: "owner@org-b.test",
      resource_type: "user_session",
      ip_address: "10.0.0.1",
    });
  });
});
