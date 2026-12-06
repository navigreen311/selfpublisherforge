/**
 * P-16: every call the audiobook hooks make maps to a mounted backend route.
 *
 * BACKEND_ROUTES mirrors FRONTEND_AUDIOBOOK_CALLS in
 * backend/tests/integration/test_p16_audiobook_routes.py, which asserts each
 * one is mounted in the FastAPI app. Here every hook is driven against a mocked
 * axios instance and each recorded (method, url) must match one of them.
 */
import React from "react";
import { renderHook, waitFor, act } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

jest.mock("sonner", () => ({
  toast: { success: jest.fn(), error: jest.fn(), info: jest.fn(), warning: jest.fn() },
}));

const calls: { method: string; url: string; body?: unknown; config?: unknown }[] = [];

function respond(url: string) {
  if (url.endsWith("/voices")) return { data: { items: [], total: 0 } };
  if (url.endsWith("/pronunciation")) return { data: { items: [], total: 0 } };
  return { data: {} };
}

jest.mock("@/lib/api", () => ({
  api: {
    get: jest.fn((url: string, config?: unknown) => {
      calls.push({ method: "GET", url, config });
      return Promise.resolve(respond(url));
    }),
    post: jest.fn((url: string, body?: unknown) => {
      calls.push({ method: "POST", url, body });
      return Promise.resolve(respond(url));
    }),
    patch: jest.fn((url: string, body?: unknown) => {
      calls.push({ method: "PATCH", url, body });
      return Promise.resolve(respond(url));
    }),
    delete: jest.fn((url: string) => {
      calls.push({ method: "DELETE", url });
      return Promise.resolve({ data: {} });
    }),
  },
}));

import * as hooks from "../hooks";

const BACKEND_ROUTES: [string, string][] = [
  ["GET", "/api/v1/audiobooks/stats"],
  ["GET", "/api/v1/audiobooks/projects/"],
  ["POST", "/api/v1/audiobooks/projects/"],
  ["POST", "/api/v1/audiobooks/projects/create-from-wizard"],
  ["GET", "/api/v1/audiobooks/projects/{project_id}"],
  ["PATCH", "/api/v1/audiobooks/projects/{project_id}"],
  ["DELETE", "/api/v1/audiobooks/projects/{project_id}"],
  ["PATCH", "/api/v1/audiobooks/projects/{project_id}/pause"],
  ["PATCH", "/api/v1/audiobooks/projects/{project_id}/resume"],
  ["GET", "/api/v1/audiobooks/projects/{project_id}/cost-estimate"],
  ["POST", "/api/v1/audiobooks/projects/{project_id}/master"],
  ["POST", "/api/v1/audiobooks/projects/{project_id}/validate"],
  ["GET", "/api/v1/audiobooks/voices"],
  ["POST", "/api/v1/audiobooks/voices/preview"],
  ["POST", "/api/v1/audiobooks/{project_id}/generate-all"],
  ["POST", "/api/v1/audiobooks/{project_id}/chapters/{chapter_id}/generate"],
  ["POST", "/api/v1/audiobooks/{project_id}/chapters/{chapter_id}/regenerate"],
  ["PATCH", "/api/v1/audiobooks/{project_id}/chapters/{chapter_id}/approve"],
  ["GET", "/api/v1/audiobooks/pronunciation"],
  ["POST", "/api/v1/audiobooks/pronunciation"],
];

const PID = "11111111-1111-1111-1111-111111111111";
const CID = "22222222-2222-2222-2222-222222222222";

function routeFor(method: string, url: string): string | undefined {
  const concrete = url.split("?")[0];
  return BACKEND_ROUTES.find(([m, template]) => {
    if (m !== method) return false;
    const pattern = new RegExp(
      "^" + template.replace(/\{project_id\}/g, PID).replace(/\{chapter_id\}/g, CID) + "$",
    );
    return pattern.test(concrete);
  })?.[1];
}

function wrapper({ children }: { children: React.ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

async function runQuery(hook: () => { isSuccess: boolean; isError: boolean }) {
  const { result } = renderHook(hook, { wrapper });
  await waitFor(() => expect(result.current.isSuccess || result.current.isError).toBe(true));
}

async function runMutation<V>(hook: () => { mutateAsync: (v: V) => Promise<unknown> }, vars: V) {
  const { result } = renderHook(hook, { wrapper });
  await act(async () => {
    await result.current.mutateAsync(vars);
  });
}

beforeEach(() => {
  calls.length = 0;
});

describe("audiobook hooks call real routes", () => {
  it("every hook's request maps to a mounted backend route", async () => {
    await runQuery(() => hooks.useAudiobookStats());
    await runQuery(() => hooks.useAudiobookProjects(1, 20));
    await runQuery(() => hooks.useAudiobookProject(PID));
    await runQuery(() => hooks.useVoices());
    await runQuery(() => hooks.usePronunciationDict(PID));
    await runQuery(() => hooks.useCostEstimate(PID));

    await runMutation(() => hooks.useCreateAudiobookProject(), { book_id: PID, voice_id: CID });
    await runMutation(() => hooks.useCreateAudiobookFromWizard(), {
      manuscript_id: PID,
      voice_id: CID,
      tier: "standard" as const,
    });
    await runMutation(() => hooks.useUpdateAudiobookProject(PID), { title: "New" });
    await runMutation(() => hooks.useDeleteAudiobookProject(), PID);
    await runMutation(() => hooks.useVoicePreview(), { voice_id: CID, text: "Hi" });
    await runMutation(() => hooks.useGenerateChapter(PID), { chapter_id: CID });
    await runMutation(() => hooks.useRegenerateChapter(PID), { chapter_id: CID });
    await runMutation(() => hooks.useGenerateAllChapters(PID), undefined);
    await runMutation(() => hooks.usePauseGeneration(PID), undefined);
    await runMutation(() => hooks.useResumeGeneration(PID), undefined);
    await runMutation(() => hooks.useApproveChapter(PID), { chapter_id: CID });
    await runMutation(() => hooks.useMasterAudiobook(PID), undefined);
    await runMutation(() => hooks.useValidateAudiobook(PID), undefined);
    await runMutation(() => hooks.useAddPronunciation(), { word: "Siobhan", phonetic: "shi-VAWN" });

    const unmatched = calls.filter((c) => !routeFor(c.method, c.url)).map((c) => `${c.method} ${c.url}`);
    expect(unmatched).toEqual([]);

    // Every route the backend exposes for the studio is exercised.
    const hit = new Set(calls.map((c) => `${c.method} ${routeFor(c.method, c.url)}`));
    for (const [m, template] of BACKEND_ROUTES) {
      expect(hit).toContain(`${m} ${template}`);
    }
  });

  it("pause/resume use PATCH on the project route; approve sends approved", async () => {
    await runMutation(() => hooks.usePauseGeneration(PID), undefined);
    await runMutation(() => hooks.useResumeGeneration(PID), undefined);
    await runMutation(() => hooks.useApproveChapter(PID), { chapter_id: CID, review_notes: "ok" });

    expect(calls.map((c) => `${c.method} ${c.url}`)).toEqual([
      `PATCH /api/v1/audiobooks/projects/${PID}/pause`,
      `PATCH /api/v1/audiobooks/projects/${PID}/resume`,
      `PATCH /api/v1/audiobooks/${PID}/chapters/${CID}/approve`,
    ]);
    expect(calls[2].body).toEqual({ approved: true, review_notes: "ok" });
  });

  it("create sends narrator_voice_id, the field the API reads", async () => {
    await runMutation(() => hooks.useCreateAudiobookProject(), { book_id: PID, voice_id: CID, title: "T" });
    expect(calls[0].body).toMatchObject({ book_id: PID, narrator_voice_id: CID, title: "T" });
    expect(calls[0].body).not.toHaveProperty("voice_id");
  });

  it("no hook exists for routes the backend does not have", () => {
    const names = Object.keys(hooks);
    expect(names).not.toContain("useExportForACX");
    expect(names).not.toContain("useExportAudiobook");
    expect(names).not.toContain("useVoiceSamples");
    expect(names).not.toContain("useCreateAudiobook");
  });

  it("voices unwrap the {items} envelope into Voice[]", () => {
    expect(
      hooks.toVoice({
        id: "v1",
        name: "Ava",
        provider: "elevenlabs",
        gender: "female",
        sample_audio_url: "https://x/a.mp3",
        cost_per_minute: "0.3000",
      }),
    ).toMatchObject({ id: "v1", name: "Ava", sample_url: "https://x/a.mp3", cost_per_minute: 0.3 });
  });
});
