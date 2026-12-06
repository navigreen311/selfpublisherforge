/**
 * P-14: every cover-design hook calls a route the backend really has, with the
 * method and body shape it expects (backend/app/modules/cover_design/router.py).
 *
 * On main these failed: editor-state used PUT (route is PATCH), ending a test
 * used POST with no body (route is PATCH), the generation poll hit
 * /covers/generation/{id} (no such route), export expected JSON (the route
 * returns the file), A/B results/vote shapes did not match.
 */
import { renderHook, waitFor, act } from "@testing-library/react";
import React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPut = jest.fn();
const mockPatch = jest.fn();
const mockDelete = jest.fn();

jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    put: (...args: unknown[]) => mockPut(...args),
    patch: (...args: unknown[]) => mockPatch(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
  },
}));

import * as hooks from "../hooks";
import {
  useSaveCoverEditorState,
  useUpdateCover,
  useEndABTest,
  useCreateABTest,
  useVote,
  useABTest,
  useABTests,
  useExportCover,
  useDuplicateCover,
  useSetActiveCover,
  useCompetitorAnalysis,
} from "../hooks";
import { fromSavedState, toSavedState } from "../editor-state";

function wrapper() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return ({ children }: { children: React.ReactNode }) =>
    React.createElement(QueryClientProvider, { client: qc }, children);
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe("cover-design hooks hit real routes", () => {
  it("saves editor state with PATCH and the backend's EditorState shape", async () => {
    mockPatch.mockResolvedValue({ data: { data: { id: "c1" } } });
    const { result } = renderHook(() => useSaveCoverEditorState("c1"), { wrapper: wrapper() });
    const editor_state = toSavedState({
      objects: [],
      background: { type: "color", value: "#123456" },
      dimensions: { width: 1600, height: 2400 },
    });
    await act(() => result.current.mutateAsync({ editor_state }));
    expect(mockPut).not.toHaveBeenCalled();
    expect(mockPatch).toHaveBeenCalledWith("/api/v1/covers/c1/editor-state", {
      editor_state: {
        layers: [],
        canvas_dimensions: { width: 1600, height: 2400 },
        custom_data: { background: { type: "color", value: "#123456" } },
      },
    });
  });

  it("updates metadata with PATCH /covers/{id}", async () => {
    mockPatch.mockResolvedValue({ data: { data: { id: "c1" } } });
    const { result } = renderHook(() => useUpdateCover("c1"), { wrapper: wrapper() });
    await act(() => result.current.mutateAsync({ title: "New" }));
    expect(mockPatch).toHaveBeenCalledWith("/api/v1/covers/c1", { title: "New" });
  });

  it("ends an A/B test with PATCH and a winner body", async () => {
    mockPatch.mockResolvedValue({ data: { data: { id: "t1", status: "ended" } } });
    const { result } = renderHook(() => useEndABTest("t1"), { wrapper: wrapper() });
    await act(() => result.current.mutateAsync({ winner_cover_id: "c2" }));
    expect(mockPost).not.toHaveBeenCalled();
    expect(mockPatch).toHaveBeenCalledWith("/api/v1/covers/ab-tests/t1/end", { winner_cover_id: "c2" });
  });

  it("creates an A/B test with cover_ids", async () => {
    mockPost.mockResolvedValue({ data: { data: { id: "t1" } } });
    const { result } = renderHook(() => useCreateABTest(), { wrapper: wrapper() });
    await act(() => result.current.mutateAsync({ name: "Which", cover_ids: ["c1", "c2"] }));
    expect(mockPost).toHaveBeenCalledWith("/api/v1/covers/ab-tests", { name: "Which", cover_ids: ["c1", "c2"] });
  });

  it("votes with a cover_id and returns votes_by_cover", async () => {
    mockPost.mockResolvedValue({ data: { data: { success: true, message: "ok", votes_by_cover: { c1: 1 } } } });
    const { result } = renderHook(() => useVote("t1"), { wrapper: wrapper() });
    const res = await act(() => result.current.mutateAsync({ cover_id: "c1" }));
    expect(mockPost).toHaveBeenCalledWith("/api/v1/covers/ab-tests/t1/vote", { cover_id: "c1" });
    expect(res.votes_by_cover).toEqual({ c1: 1 });
  });

  it("reads A/B results and the list from the static /ab-tests routes", async () => {
    const results = { test: { id: "t1" }, votes_by_cover: { c1: 2 }, covers: [], winner: null };
    mockGet.mockImplementation((url: string) =>
      Promise.resolve({ data: { data: url.endsWith("/ab-tests") ? [results.test] : results } })
    );
    const one = renderHook(() => useABTest("t1"), { wrapper: wrapper() });
    await waitFor(() => expect(one.result.current.isSuccess).toBe(true));
    expect(one.result.current.data?.votes_by_cover).toEqual({ c1: 2 });
    const list = renderHook(() => useABTests(), { wrapper: wrapper() });
    await waitFor(() => expect(list.result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith("/api/v1/covers/ab-tests/t1");
    expect(mockGet).toHaveBeenCalledWith("/api/v1/covers/ab-tests");
  });

  it("exports as a file download (blob), not JSON", async () => {
    const blob = new Blob(["x"], { type: "image/png" });
    mockPost.mockResolvedValue({ data: blob, headers: { "content-disposition": 'attachment; filename="My_Cover_300dpi.png"' } });
    const { result } = renderHook(() => useExportCover("c1"), { wrapper: wrapper() });
    const res = await act(() => result.current.mutateAsync({ format: "png" }));
    expect(mockPost).toHaveBeenCalledWith("/api/v1/covers/c1/export", { format: "png" }, { responseType: "blob" });
    expect(res).toEqual({ blob, filename: "My_Cover_300dpi.png" });
  });

  it("duplicates and sets the active cover on routes that exist", async () => {
    mockPost.mockResolvedValue({ data: { data: { id: "c9", book_id: "b1" } } });
    const dup = renderHook(() => useDuplicateCover("c1"), { wrapper: wrapper() });
    await act(() => dup.result.current.mutateAsync({ title: "Copy" }));
    expect(mockPost).toHaveBeenCalledWith("/api/v1/covers/c1/duplicate", { title: "Copy" });
    const active = renderHook(() => useSetActiveCover("b1"), { wrapper: wrapper() });
    await act(() => active.result.current.mutateAsync({ cover_id: "c9" }));
    expect(mockPost).toHaveBeenCalledWith("/api/v1/covers/book/b1/active", { cover_id: "c9" });
  });

  it("calls GET /covers/competitor-analysis", async () => {
    mockGet.mockResolvedValue({ data: { data: { genre: "romance", analyses: [] } } });
    const { result } = renderHook(() => useCompetitorAnalysis("romance"), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith("/api/v1/covers/competitor-analysis?genre=romance");
  });

  it("no longer exports hooks for routes that do not exist", () => {
    expect((hooks as Record<string, unknown>).usePollGenerationStatus).toBeUndefined();
    expect((hooks as Record<string, unknown>).useStartCoverGeneration).toBeUndefined();
  });
});

describe("editor state mapping", () => {
  it("round-trips through the saved shape", () => {
    const state = {
      objects: [
        {
          id: "t1", type: "text" as const, x: 1, y: 2, width: 3, height: 4, rotation: 0,
          opacity: 1, locked: false, visible: true, zIndex: 0, properties: { text: "Hi" },
        },
      ],
      background: { type: "color" as const, value: "#abcdef" },
      dimensions: { width: 100, height: 200 },
    };
    const cover = { metadata: { editor_state: toSavedState(state) } } as never;
    expect(fromSavedState(cover)).toEqual(state);
  });
});
