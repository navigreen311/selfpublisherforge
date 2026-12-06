/**
 * P-13: specialty hooks call the routes the API actually mounts, unwrap the
 * `{ data }` envelope, and the legacy /specialty-books pages forward to the
 * live studios. Each path below was wrong on main (cookbook id missing,
 * `/comic-books/panels/{page}`, `/calculate-nutrition`, `/improve-instructions`,
 * deleted `/api/v1/specialty-books/...` routes, "Coming soon" pages).
 */
import React from "react";
import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

jest.mock("@/lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), delete: jest.fn() },
}));
jest.mock("@/hooks/use-api", () => ({ extractApiError: jest.fn((e: Error) => e.message || "Error") }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("next/navigation", () => ({ redirect: jest.fn() }));

import { unwrapData } from "../api-envelope";
import {
  useCalculateNutrition,
  useCookbook,
  useCookbookRecipes,
  useCreateRecipe,
  useDeleteRecipe,
  useGenerateRecipeImage,
  useGenerateShoppingList,
  useImproveInstructions,
  useRecipe,
  useScaleRecipe,
  useUpdateRecipe,
} from "../cookbook/hooks";
import { useComicPanels, useCreatePanel, useGeneratePanelArt } from "../comic/hooks";

const { api } = jest.requireMock("@/lib/api");
const { redirect } = jest.requireMock("next/navigation");

const CB = "/api/v1/specialty/cookbook-books";
const COMIC = "/api/v1/specialty/comic-books";

function wrapper() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return function W({ children }: { children: React.ReactNode }) {
    return React.createElement(QueryClientProvider, { client: qc }, children);
  };
}

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockResolvedValue({ data: { data: {} } });
  api.post.mockResolvedValue({ data: { data: { status: "estimated" } } });
  api.patch.mockResolvedValue({ data: { data: {} } });
  api.delete.mockResolvedValue({ data: undefined });
});

describe("unwrapData", () => {
  it("unwraps a SuccessResponse envelope", () => {
    expect(unwrapData({ data: { id: "1" } })).toEqual({ id: "1" });
  });
  it("leaves bare payloads and payloads with more keys alone", () => {
    expect(unwrapData({ items: [], total: 0 })).toEqual({ items: [], total: 0 });
    expect(unwrapData<Record<string, number>>({ data: 1, meta: 2 })).toEqual({ data: 1, meta: 2 });
    const blob = new Blob(["x"]);
    expect(unwrapData(blob)).toBe(blob);
  });
});

describe("cookbook hooks hit cookbook-scoped routes", () => {
  it("unwraps the cookbook detail envelope", async () => {
    api.get.mockResolvedValueOnce({ data: { data: { id: "cb1", title: "Kitchen" } } });
    const { result } = renderHook(() => useCookbook("cb1"), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual({ id: "cb1", title: "Kitchen" });
  });

  it("reads a recipe under its cookbook", async () => {
    const { result } = renderHook(() => useRecipe("cb1", "r1"), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(api.get).toHaveBeenCalledWith(`${CB}/cb1/recipes/r1`);
  });

  it("flattens recipes from the chapters list", async () => {
    api.get.mockResolvedValueOnce({
      data: { data: [{ id: "ch1", recipes: [{ id: "r1" }] }, { id: "ch2", recipes: [{ id: "r2" }] }] },
    });
    const { result } = renderHook(() => useCookbookRecipes("cb1"), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.data).toHaveLength(2));
    expect(api.get).toHaveBeenCalledWith(`${CB}/cb1/chapters`);
  });

  it.each([
    ["create", () => useCreateRecipe("cb1"), { chapter_id: "ch1", title: "Soup" }, "post", `${CB}/cb1/chapters/ch1/recipes`, { title: "Soup" }],
    ["update", () => useUpdateRecipe("cb1", "r1"), { title: "New" }, "patch", `${CB}/cb1/recipes/r1`, { title: "New" }],
    ["image", () => useGenerateRecipeImage("cb1", "r1"), undefined, "post", `${CB}/cb1/recipes/r1/generate-image`, {}],
    ["scale", () => useScaleRecipe("cb1", "r1"), { scaling_factor: 2 }, "post", `${CB}/cb1/recipes/r1/scale`, { factor: 2 }],
    ["improve", () => useImproveInstructions("cb1"), { recipeId: "r1" }, "post", `${CB}/cb1/recipes/r1/improve`, {}],
  ])("%s calls the real route", async (_name, hook, vars, method, url, body) => {
    const { result } = renderHook(hook as () => { mutateAsync: (v: unknown) => Promise<unknown> }, {
      wrapper: wrapper(),
    });
    await act(async () => {
      await result.current.mutateAsync(vars);
    });
    expect(api[method as "post" | "patch"]).toHaveBeenCalledWith(url, body);
  });

  it("nutrition posts to /nutrition (not /calculate-nutrition)", async () => {
    const { result } = renderHook(() => useCalculateNutrition("cb1", "r1"), { wrapper: wrapper() });
    await act(async () => {
      await result.current.mutateAsync();
    });
    expect(api.post).toHaveBeenCalledWith(`${CB}/cb1/recipes/r1/nutrition`);
  });

  it("delete and shopping list are cookbook-scoped", async () => {
    const del = renderHook(() => useDeleteRecipe("cb1", "r1"), { wrapper: wrapper() });
    const shop = renderHook(() => useGenerateShoppingList("cb1", "p1"), { wrapper: wrapper() });
    await act(async () => {
      await del.result.current.mutateAsync();
      await shop.result.current.mutateAsync();
    });
    expect(api.delete).toHaveBeenCalledWith(`${CB}/cb1/recipes/r1`);
    expect(api.post).toHaveBeenCalledWith(`${CB}/cb1/meal-plans/p1/shopping-list`);
  });
});

describe("comic panel hooks use the page-scoped route", () => {
  it("lists panels under the comic page", async () => {
    api.get.mockResolvedValueOnce({ data: { data: [{ id: "pn1" }] } });
    const { result } = renderHook(() => useComicPanels("c1", "p1"), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(api.get).toHaveBeenCalledWith(`${COMIC}/c1/pages/p1/panels`);
    expect(result.current.data).toEqual([{ id: "pn1" }]);
  });

  it("creates panels and generates art under the comic page", async () => {
    const create = renderHook(() => useCreatePanel("c1", "p1"), { wrapper: wrapper() });
    const art = renderHook(() => useGeneratePanelArt("c1", "p1"), { wrapper: wrapper() });
    await act(async () => {
      await create.result.current.mutateAsync({ description: "x" });
      await art.result.current.mutateAsync({ panelId: "pn1" });
    });
    expect(api.post).toHaveBeenCalledWith(`${COMIC}/c1/pages/p1/panels`, { description: "x" });
    expect(api.post).toHaveBeenCalledWith(`${COMIC}/c1/pages/p1/panels/pn1/generate-art`, {
      art_prompt: undefined,
    });
  });
});

describe("legacy /specialty-books pages forward to the live studios", () => {
  it("children's list and detail", async () => {
    const list = (await import("@/app/(dashboard)/specialty-books/childrens/page")).default;
    const detail = (await import("@/app/(dashboard)/specialty-books/childrens/[id]/page")).default;
    list();
    await detail({ params: Promise.resolve({ id: "b 1" }) });
    expect(redirect).toHaveBeenCalledWith("/specialty/childrens-books");
    expect(redirect).toHaveBeenCalledWith("/specialty/childrens-books/b%201");
  });

  it("puzzles list and detail (no more 'Coming soon')", async () => {
    const list = (await import("@/app/(dashboard)/specialty-books/puzzles/page")).default;
    const detail = (await import("@/app/(dashboard)/specialty-books/puzzles/[id]/page")).default;
    list();
    await detail({ params: Promise.resolve({ id: "pz1" }) });
    expect(redirect).toHaveBeenCalledWith("/specialty/puzzle-books");
    expect(redirect).toHaveBeenCalledWith("/specialty/puzzle-books/pz1");
  });

  it("the index", async () => {
    const index = (await import("@/app/(dashboard)/specialty-books/page")).default;
    index();
    expect(redirect).toHaveBeenCalledWith("/specialty/childrens-books");
  });
});
