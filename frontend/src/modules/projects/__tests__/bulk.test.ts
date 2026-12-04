import { renderHook, act } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";

const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({
  api: { post: (...args: unknown[]) => mockPost(...args) },
}));

import { useBulkDelete, useBulkExport, useBulkStatus, useBulkTags, saveBlob } from "../bulk";

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: React.ReactNode }) =>
    React.createElement(QueryClientProvider, { client }, children);
}

const result = { action: "status", requested: 1, succeeded: 1, failed: 0, results: [] };

describe("bulk project hooks", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    // jsdom has no object URLs.
    (URL as unknown as { createObjectURL: () => string }).createObjectURL = jest.fn(() => "blob:x");
    (URL as unknown as { revokeObjectURL: () => void }).revokeObjectURL = jest.fn();
  });

  it.each([
    [useBulkStatus, "status", { project_ids: ["a"], status: "archived" }],
    [useBulkTags, "tags", { project_ids: ["a"], add: ["x"] }],
    [useBulkDelete, "delete", { project_ids: ["a"] }],
  ] as const)("posts to the %s endpoint", async (hook, path, vars) => {
    mockPost.mockResolvedValue({ data: result });
    const { result: r } = renderHook(() => (hook as () => { mutateAsync: (v: unknown) => Promise<unknown> })(), {
      wrapper: wrapper(),
    });
    let out: unknown;
    await act(async () => {
      out = await r.current.mutateAsync(vars);
    });
    expect(mockPost).toHaveBeenCalledWith(`/api/v1/bulk/projects/${path}`, vars);
    expect(out).toEqual(result);
  });

  it("downloads the export the server returns and reads its counts", async () => {
    const blob = new Blob(["id,title\r\n"], { type: "text/csv" });
    mockPost.mockResolvedValue({ data: blob, headers: { "x-bulk-exported": "2", "x-bulk-failed": "1" } });
    const click = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const { result: r } = renderHook(() => useBulkExport(), { wrapper: wrapper() });

    let out: { filename: string; exported: number | null; failed: number | null } | undefined;
    await act(async () => {
      out = await r.current.mutateAsync({ project_ids: ["a", "b", "c"], format: "csv" });
    });

    expect(mockPost).toHaveBeenCalledWith(
      "/api/v1/bulk/projects/export",
      { project_ids: ["a", "b", "c"], format: "csv" },
      { responseType: "blob" },
    );
    expect(URL.createObjectURL).toHaveBeenCalledWith(blob);
    expect(click).toHaveBeenCalled();
    expect(out?.filename).toMatch(/^projects-\d{14}\.csv$/);
    expect(out?.exported).toBe(2);
    expect(out?.failed).toBe(1);
    click.mockRestore();
  });

  it("reports unknown counts when the headers are not visible (CORS)", async () => {
    mockPost.mockResolvedValue({ data: new Blob(["{}"]), headers: {} });
    const click = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const { result: r } = renderHook(() => useBulkExport(), { wrapper: wrapper() });
    let out: { exported: number | null; failed: number | null } | undefined;
    await act(async () => {
      out = await r.current.mutateAsync({ project_ids: ["a"], format: "json" });
    });
    expect(out?.exported).toBeNull();
    expect(out?.failed).toBeNull();
    click.mockRestore();
  });

  it("saveBlob clicks a temporary link and cleans it up", () => {
    const click = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    saveBlob(new Blob(["x"]), "f.csv");
    expect(click).toHaveBeenCalledTimes(1);
    expect(document.querySelector("a[download]")).toBeNull();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:x");
    click.mockRestore();
  });
});
