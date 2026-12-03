/**
 * P-16: dictation hooks call the real routes and read the API's shapes.
 */
import React from "react";
import { renderHook, waitFor, act } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mockCalls: { method: string; url: string; body?: unknown }[] = [];

jest.mock("@/lib/api", () => ({
  api: {
    get: jest.fn((url: string) => {
      mockCalls.push({ method: "GET", url });
      if (url.endsWith("/commands")) {
        return Promise.resolve({
          data: {
            commands: [
              { id: "c1", trigger_phrase: "new paragraph", action: "new_paragraph", is_system: true },
              { id: "c2", trigger_phrase: "sign off", action: "insert_text", is_system: false },
            ],
            total: 2,
          },
        });
      }
      return Promise.resolve({ data: {} });
    }),
    post: jest.fn((url: string, body?: unknown) => {
      mockCalls.push({ method: "POST", url, body });
      return Promise.resolve({
        data: {
          refined_text: "Hello.",
          original_length: 2,
          refined_length: 1,
          refinement_method: "regex_fallback",
          ai_refined: false,
          style_applied: false,
          notice: "not configured",
          diff: [{ type: "removed", original_text: "um", new_text: "" }],
        },
      });
    }),
    patch: jest.fn(() => Promise.resolve({ data: {} })),
    delete: jest.fn(() => Promise.resolve({ data: {} })),
  },
}));

import { useRefineText, useRefineSession, useDictationCommands } from "../hooks";

function wrapper({ children }: { children: React.ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  mockCalls.length = 0;
});

it("one-off refine posts to /refine-text and maps the diff", async () => {
  const { result } = renderHook(() => useRefineText(), { wrapper });
  let data: Awaited<ReturnType<typeof result.current.mutateAsync>> | undefined;
  await act(async () => {
    data = await result.current.mutateAsync({ text: "um hello" });
  });
  expect(mockCalls[0]).toMatchObject({ method: "POST", url: "/api/v1/dictation/refine-text" });
  expect(data?.ai_refined).toBe(false);
  expect(data?.diff).toEqual([{ type: "removed", rawText: "um", refinedText: "" }]);
});

it("session refine posts to the session route and returns the refine result", async () => {
  const { result } = renderHook(() => useRefineSession(), { wrapper });
  let data: Awaited<ReturnType<typeof result.current.mutateAsync>> | undefined;
  await act(async () => {
    data = await result.current.mutateAsync({ id: "s1", request: {} });
  });
  expect(mockCalls[0]).toMatchObject({ method: "POST", url: "/api/v1/dictation/sessions/s1/refine" });
  expect(data?.refined_text).toBe("Hello.");
  expect(data?.diff).toEqual([{ type: "removed", rawText: "um", refinedText: "" }]);
});

it("commands unwrap {commands} into the panel's shape", async () => {
  const { result } = renderHook(() => useDictationCommands(), { wrapper });
  await waitFor(() => expect(result.current.isSuccess).toBe(true));
  expect(result.current.data).toEqual([
    { id: "c1", phrase: "new paragraph", action: "new_paragraph", active: true, builtIn: true },
    { id: "c2", phrase: "sign off", action: "insert_text", active: true, builtIn: false },
  ]);
});
