import { renderHook, act, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPatch = jest.fn();
const mockPut = jest.fn();
const mockDelete = jest.fn();
jest.mock("@/lib/api", () => ({
  api: {
    get: (...a: unknown[]) => mockGet(...a),
    post: (...a: unknown[]) => mockPost(...a),
    patch: (...a: unknown[]) => mockPatch(...a),
    put: (...a: unknown[]) => mockPut(...a),
    delete: (...a: unknown[]) => mockDelete(...a),
  },
}));

import {
  penNameInUseProjects,
  useCreatePenName,
  useDeletePenName,
  usePenNameAnalytics,
  usePenNames,
  useSetDefaultPenName,
  useUpdatePenName,
} from "../hooks";

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: React.ReactNode }) =>
    React.createElement(QueryClientProvider, { client }, children);
}

describe("pen name hooks", () => {
  beforeEach(() => jest.clearAllMocks());

  it("lists pen names and analytics", async () => {
    mockGet.mockImplementation((url: string) =>
      Promise.resolve({
        data: url.endsWith("analytics") ? { items: [], revenue_basis: "b" } : { pen_names: [], total: 0, default_pen_name_id: null },
      }),
    );
    const list = renderHook(() => usePenNames(), { wrapper: wrapper() });
    const stats = renderHook(() => usePenNameAnalytics(), { wrapper: wrapper() });
    await waitFor(() => expect(list.result.current.isSuccess).toBe(true));
    await waitFor(() => expect(stats.result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith("/api/v1/pen-names/");
    expect(mockGet).toHaveBeenCalledWith("/api/v1/pen-names/analytics");
    expect(stats.result.current.data?.revenue_basis).toBe("b");
  });

  it("creates, updates and sets the default", async () => {
    mockPost.mockResolvedValue({ data: { id: "n" } });
    mockPatch.mockResolvedValue({ data: { id: "n" } });
    mockPut.mockResolvedValue({ data: { default_pen_name_id: "n" } });
    const w = wrapper();
    const create = renderHook(() => useCreatePenName(), { wrapper: w });
    const update = renderHook(() => useUpdatePenName(), { wrapper: w });
    const def = renderHook(() => useSetDefaultPenName(), { wrapper: w });
    await act(async () => {
      await create.result.current.mutateAsync({ name: "A" });
      await update.result.current.mutateAsync({ id: "n", data: { bio: "b" } });
      await def.result.current.mutateAsync(null);
    });
    expect(mockPost).toHaveBeenCalledWith("/api/v1/pen-names/", { name: "A" });
    expect(mockPatch).toHaveBeenCalledWith("/api/v1/pen-names/n", { bio: "b" });
    expect(mockPut).toHaveBeenCalledWith("/api/v1/pen-names/default", { pen_name_id: null });
  });

  it("sends the delete decision as query parameters", async () => {
    mockDelete.mockResolvedValue({ data: {} });
    const del = renderHook(() => useDeletePenName(), { wrapper: wrapper() });
    await act(async () => {
      await del.result.current.mutateAsync({ id: "a" });
      await del.result.current.mutateAsync({ id: "a", reassignTo: "b" });
      await del.result.current.mutateAsync({ id: "a", unassign: true });
    });
    expect(mockDelete).toHaveBeenNthCalledWith(1, "/api/v1/pen-names/a", { params: {} });
    expect(mockDelete).toHaveBeenNthCalledWith(2, "/api/v1/pen-names/a", { params: { reassign_to: "b" } });
    expect(mockDelete).toHaveBeenNthCalledWith(3, "/api/v1/pen-names/a", { params: { unassign: "true" } });
  });

  it("recognises only a 409 PEN_NAME_IN_USE refusal", () => {
    const details = [{ project_id: "p", title: "T" }];
    expect(
      penNameInUseProjects({ response: { status: 409, data: { error: { code: "PEN_NAME_IN_USE", details } } } }),
    ).toEqual(details);
    expect(penNameInUseProjects({ response: { status: 409, data: { error: { code: "OTHER" } } } })).toBeNull();
    expect(penNameInUseProjects({ response: { status: 404, data: {} } })).toBeNull();
    expect(penNameInUseProjects(new Error("x"))).toBeNull();
    expect(penNameInUseProjects(null)).toBeNull();
  });
});
