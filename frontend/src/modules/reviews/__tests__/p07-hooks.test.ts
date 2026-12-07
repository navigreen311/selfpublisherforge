import { renderHook, waitFor, act } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";

// P-07: the review hooks call the real endpoints with the real bodies
// (alert rules, widget CRUD, per-review widget publish, CSV import), and the
// fake "send ARC reminder" hook is gone.

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPatch = jest.fn();
const mockDelete = jest.fn();

jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    patch: (...args: unknown[]) => mockPatch(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
  },
}));

import * as hooks from "../hooks";
import { AlertType } from "../types";
import { reviewApiErrorMessage } from "../errors";

function wrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return ({ children }: { children: React.ReactNode }) =>
    React.createElement(QueryClientProvider, { client }, children);
}

describe("P-07 review hooks", () => {
  beforeEach(() => jest.clearAllMocks());

  it("lists, creates, toggles and deletes alert rules at /alerts/rules", async () => {
    mockGet.mockResolvedValueOnce({ data: [] });
    const list = renderHook(() => hooks.useAlertRules(), { wrapper: wrapper() });
    await waitFor(() => expect(list.result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith("/api/v1/reviews/alerts/rules");

    mockPost.mockResolvedValueOnce({ data: { id: "r1" } });
    const create = renderHook(() => hooks.useCreateAlertRule(), { wrapper: wrapper() });
    act(() => create.result.current.mutate({ alert_type: AlertType.VELOCITY_DROP, book_id: "b1" }));
    await waitFor(() => expect(create.result.current.isSuccess).toBe(true));
    expect(mockPost).toHaveBeenCalledWith("/api/v1/reviews/alerts/rules", {
      alert_type: "velocity_drop",
      book_id: "b1",
    });

    mockPatch.mockResolvedValueOnce({ data: { id: "r1", active: false } });
    const update = renderHook(() => hooks.useUpdateAlertRule(), { wrapper: wrapper() });
    act(() => update.result.current.mutate({ id: "r1", updates: { active: false } }));
    await waitFor(() => expect(update.result.current.isSuccess).toBe(true));
    expect(mockPatch).toHaveBeenCalledWith("/api/v1/reviews/alerts/rules/r1", { active: false });

    mockDelete.mockResolvedValueOnce({});
    const del = renderHook(() => hooks.useDeleteAlertRule(), { wrapper: wrapper() });
    act(() => del.result.current.mutate("r1"));
    await waitFor(() => expect(del.result.current.isSuccess).toBe(true));
    expect(mockDelete).toHaveBeenCalledWith("/api/v1/reviews/alerts/rules/r1");
  });

  it("publishes a review to the widget with PATCH widget_published", async () => {
    mockPatch.mockResolvedValueOnce({ data: { id: "rv1", widget_published: true } });
    const { result } = renderHook(() => hooks.usePublishReviewToWidget(), { wrapper: wrapper() });
    act(() => result.current.mutate({ reviewId: "rv1", published: true }));
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockPatch).toHaveBeenCalledWith("/api/v1/reviews/rv1", { widget_published: true });
  });

  it("creates and rotates widgets at /widgets", async () => {
    mockPost.mockResolvedValueOnce({ data: { id: "w1" } });
    const create = renderHook(() => hooks.useCreateReviewWidget(), { wrapper: wrapper() });
    act(() => create.result.current.mutate({ book_id: "b1" }));
    await waitFor(() => expect(create.result.current.isSuccess).toBe(true));
    expect(mockPost).toHaveBeenCalledWith("/api/v1/reviews/widgets", { book_id: "b1" });

    mockPatch.mockResolvedValueOnce({ data: { id: "w1" } });
    const update = renderHook(() => hooks.useUpdateReviewWidget(), { wrapper: wrapper() });
    act(() => update.result.current.mutate({ id: "w1", updates: { rotate_token: true } }));
    await waitFor(() => expect(update.result.current.isSuccess).toBe(true));
    expect(mockPatch).toHaveBeenCalledWith("/api/v1/reviews/widgets/w1", { rotate_token: true });
  });

  it("imports pasted CSV and passes trend periods the API accepts", async () => {
    mockPost.mockResolvedValueOnce({ data: { imported: 1, skipped_duplicates: 0, errors: [] } });
    const imp = renderHook(() => hooks.useImportReviews(), { wrapper: wrapper() });
    act(() => imp.result.current.mutate({ book_id: "b1", csv_text: "rating\n5\n" }));
    await waitFor(() => expect(imp.result.current.isSuccess).toBe(true));
    expect(mockPost).toHaveBeenCalledWith("/api/v1/reviews/import", { book_id: "b1", csv_text: "rating\n5\n" });

    mockGet.mockResolvedValueOnce({ data: { period: "3m", data: [] } });
    const trend = renderHook(() => hooks.useSentimentTrend(undefined, "3m"), { wrapper: wrapper() });
    await waitFor(() => expect(trend.result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith("/api/v1/reviews/sentiment-trend", { params: { period: "3m" } });
  });

  it("no longer exposes the fake ARC reminder or the stub alert hooks", () => {
    const exported = hooks as Record<string, unknown>;
    expect(exported.useSendARCReminder).toBeUndefined();
    expect(exported.useCreateReviewAlert).toBeUndefined();
    expect(exported.useDeleteReviewAlert).toBeUndefined();
  });

  it("reads the API error envelope for messages such as the 503", () => {
    const err = { response: { data: { error: { message: "AI text generation is not configured" } } } };
    expect(reviewApiErrorMessage(err, "fallback")).toBe("AI text generation is not configured");
    expect(reviewApiErrorMessage({ response: { data: { detail: "Book not found" } } }, "x")).toBe("Book not found");
    expect(reviewApiErrorMessage(new Error("boom"), "fallback")).toBe("fallback");
  });
});
