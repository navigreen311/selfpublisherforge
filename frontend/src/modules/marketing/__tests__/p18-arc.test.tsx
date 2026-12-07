/**
 * P-18: ARC campaign frontend <-> backend wiring.
 *
 * The backend routes are GET/DELETE /arc/{id}, POST /arc/{id}/recipients,
 * /arc/{id}/send and /arc/{id}/send-reminder (tests/integration/
 * test_p18_competitors_marketing.py proves them; test_p18_frontend_routes.py
 * proves every path these hooks build is mounted). Send and reminder return
 * `{data, delivery}`; the UI reports what the mail server accepted instead of
 * a blanket "sent". On main the ARC table's Send button did nothing and the
 * reminder hook toasted "Reminder sent successfully" for a call that sent nothing.
 */
import React from "react";
import { render, screen, fireEvent, waitFor, renderHook } from "@testing-library/react";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mockGet = jest.fn();
const mockPost = jest.fn();

jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
  },
}));

const mockToast = { success: jest.fn(), error: jest.fn(), info: jest.fn() };
jest.mock("sonner", () => ({
  get toast() {
    return mockToast;
  },
}));

import {
  useARCCampaignDetail,
  useAddARCRecipients,
  useSendARCCopies,
  useSendARCReminder,
} from "../hooks";
import { ARCTable } from "../components/ARCTable";

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const Wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return Wrapper;
}

const campaign = {
  id: "arc-1",
  org_id: "o",
  book_id: "b",
  name: "Spring ARC",
  status: "draft" as const,
  total_copies: 2,
  sent_copies: 0,
  reviews_received: 0,
  recipients: [],
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
};

beforeEach(() => {
  jest.clearAllMocks();
});

describe("ARC hooks use the /arc/{id} routes", () => {
  it("reads one campaign from GET /arc/{id}", async () => {
    mockGet.mockResolvedValueOnce({ data: { data: campaign } });
    const { result } = renderHook(() => useARCCampaignDetail("arc-1"), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith("/api/v1/marketing/arc/arc-1");
    expect(result.current.data?.name).toBe("Spring ARC");
  });

  it("adds recipients with POST /arc/{id}/recipients {recipients}", async () => {
    mockPost.mockResolvedValueOnce({ data: { data: { ...campaign, total_copies: 3 } } });
    const { result } = renderHook(() => useAddARCRecipients("arc-1"), { wrapper: wrapper() });
    const out = await result.current.mutateAsync([{ name: "Cy", email: "cy@example.com" }]);
    expect(mockPost).toHaveBeenCalledWith("/api/v1/marketing/arc/arc-1/recipients", {
      recipients: [{ name: "Cy", email: "cy@example.com" }],
    });
    expect(out.total_copies).toBe(3);
  });

  it("reports what the mail server accepted after a send", async () => {
    mockPost.mockResolvedValueOnce({
      data: {
        data: { ...campaign, sent_copies: 1, status: "active" },
        delivery: { attempted: 2, sent: 1, failed: [{ recipient_id: "r2", email: "bob@example.com" }] },
      },
    });
    const { result } = renderHook(() => useSendARCCopies(), { wrapper: wrapper() });
    await result.current.mutateAsync({ campaign_id: "arc-1" });
    expect(mockPost).toHaveBeenCalledWith("/api/v1/marketing/arc/arc-1/send", {});
    expect(mockToast.success).toHaveBeenCalledWith("1 of 2 ARC emails sent.");
    expect(mockToast.error).toHaveBeenCalledWith("1 could not be delivered: bob@example.com");
  });

  it("does not claim a reminder was sent when nobody was waiting", async () => {
    mockPost.mockResolvedValueOnce({
      data: { data: campaign, delivery: { attempted: 0, sent: 0, failed: [] } },
    });
    const { result } = renderHook(() => useSendARCReminder("arc-1"), { wrapper: wrapper() });
    await result.current.mutateAsync({});
    expect(mockPost).toHaveBeenCalledWith("/api/v1/marketing/arc/arc-1/send-reminder", {});
    expect(mockToast.success).not.toHaveBeenCalled();
    expect(mockToast.info).toHaveBeenCalledWith("No recipients are waiting for a review.");
  });

  it("surfaces the 503 when email is not configured", async () => {
    const err = Object.assign(new Error("Request failed with status code 503"), {
      response: { status: 503, data: { error: { code: "EMAIL_NOT_CONFIGURED", message: "Email delivery is not configured" } } },
    });
    mockPost.mockRejectedValueOnce(err);
    const { result } = renderHook(() => useSendARCCopies("arc-1"), { wrapper: wrapper() });
    await expect(result.current.mutateAsync({})).rejects.toBeTruthy();
    expect(mockToast.success).not.toHaveBeenCalled();
    expect(mockToast.error).toHaveBeenCalled();
  });
});

describe("ARCTable Send button", () => {
  it("emails the campaign's copies through POST /arc/{id}/send", async () => {
    mockPost.mockResolvedValueOnce({
      data: { data: { ...campaign, sent_copies: 2, status: "completed" }, delivery: { attempted: 2, sent: 2, failed: [] } },
    });
    const W = wrapper();
    render(<W><ARCTable campaigns={[campaign]} /></W>);
    fireEvent.click(screen.getByRole("button", { name: "Send copies for Spring ARC" }));
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/api/v1/marketing/arc/arc-1/send", {}));
    await waitFor(() => expect(mockToast.success).toHaveBeenCalledWith("2 of 2 ARC emails sent."));
  });
});
