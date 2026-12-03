import { renderHook, waitFor, act } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";

// FX-05: "New book" creates a real Book through POST /api/v1/books, and the
// editor's title edit is saved through PATCH /api/v1/books/{id}.

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPatch = jest.fn();

jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    patch: (...args: unknown[]) => mockPatch(...args),
  },
}));

import {
  useBook,
  useCreateBook,
  useUpdateBook,
  useWritingAnalytics,
  useExportManuscript,
} from "../hooks";

function createWrapper(queryClient?: QueryClient) {
  const client =
    queryClient ??
    new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
  return ({ children }: { children: React.ReactNode }) =>
    React.createElement(QueryClientProvider, { client }, children);
}

const book = {
  id: "b1",
  title: "The Lighthouse Keeper",
  status: "draft",
  project_id: "p1",
  chapter_count: 0,
  word_count: 0,
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
};

describe("Writing Studio book hooks", () => {
  beforeEach(() => jest.clearAllMocks());

  it("useCreateBook posts to /api/v1/books and invalidates the book list", async () => {
    mockPost.mockResolvedValueOnce({ data: book });
    const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
    const invalidate = jest.spyOn(client, "invalidateQueries");

    const { result } = renderHook(() => useCreateBook(), { wrapper: createWrapper(client) });
    act(() => {
      result.current.mutate({ title: "The Lighthouse Keeper", type: "book", genre: "Fiction" });
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(mockPost).toHaveBeenCalledWith("/api/v1/books", {
      title: "The Lighthouse Keeper",
      type: "book",
      genre: "Fiction",
    });
    expect(result.current.data?.id).toBe("b1");
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["books"] });
  });

  it("useUpdateBook patches /api/v1/books/{id}", async () => {
    mockPatch.mockResolvedValueOnce({ data: { ...book, title: "Renamed" } });
    const { result } = renderHook(() => useUpdateBook("b1"), { wrapper: createWrapper() });
    act(() => {
      result.current.mutate({ title: "Renamed" });
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockPatch).toHaveBeenCalledWith("/api/v1/books/b1", { title: "Renamed" });
    expect(result.current.data?.title).toBe("Renamed");
  });

  it("useBook fetches one book and stays idle without an id", async () => {
    mockGet.mockResolvedValueOnce({ data: book });
    const { result } = renderHook(() => useBook("b1"), { wrapper: createWrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith("/api/v1/books/b1");

    mockGet.mockClear();
    const idle = renderHook(() => useBook(""), { wrapper: createWrapper() });
    await waitFor(() => expect(idle.result.current.fetchStatus).toBe("idle"));
    expect(mockGet).not.toHaveBeenCalled();
  });

  it("useWritingAnalytics sends the period the backend reads", async () => {
    mockGet.mockResolvedValueOnce({
      data: {
        period: "7d",
        total_words: 0,
        sessions_count: 0,
        avg_wpm: 0,
        streak: 0,
        daily_data: [],
        by_manuscript: [],
        session_log: [],
      },
    });
    const { result } = renderHook(() => useWritingAnalytics("7d"), { wrapper: createWrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith("/api/v1/writing/analytics", { params: { period: "7d" } });
  });

  it("useExportManuscript returns the data: URL the card menu downloads", async () => {
    mockPost.mockResolvedValueOnce({
      data: { download_url: "data:text/plain;base64,SGk=", format: "txt", filename: "x.txt", size_bytes: 2 },
    });
    const { result } = renderHook(() => useExportManuscript(), { wrapper: createWrapper() });
    act(() => {
      result.current.mutate({ manuscriptId: "b1", format: "txt" });
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockPost).toHaveBeenCalledWith("/api/v1/manuscripts/b1/export", { format: "txt" });
    expect(result.current.data?.download_url.startsWith("data:")).toBe(true);
  });
});
