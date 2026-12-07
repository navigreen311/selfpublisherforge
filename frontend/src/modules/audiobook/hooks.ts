"use client";

import { useState, useEffect, useRef, useCallback } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { extractApiError } from "@/hooks/use-api";
import type {
  AudiobookProject,
  AudiobookProjectDetail,
  AudiobookChapterSummary,
  AudiobookStats,
  Voice,
  GenerationJob,
  CostEstimate,
  ACXValidationResult,
  PronunciationEntry,
  AudiobookWSEvent,
  CreateAudiobookProjectPayload,
  UpdateAudiobookProjectPayload,
  AudiobookWizardCreateRequest,
  PaginatedResponse,
} from "./types";

export type * from "./types";
import { useAudiobookStudioStore } from "./store";

// ---------------------------------------------------------------------------
// Routes
// ---------------------------------------------------------------------------
// Every path below is a mounted backend route (see
// backend/tests/integration/test_p16_audiobook_routes.py, which lists the same
// set). Project CRUD, pause/resume, cost estimate, mastering and validation
// live under /audiobooks/projects; chapter generation under /audiobooks/{id}.
//
// Deliberately absent:
// - per-segment regenerate: the backend answers 501 by design (no segment
//   boundaries are recorded), so the UI offers whole-chapter regenerate only;
// - export / "export for ACX": no worker processes export jobs and the export
//   routes key on a different table, so the studio offers Master + Validate
//   ACX instead of a download that would never finish.

const BASE = "/api/v1/audiobooks";

export const audiobookRoutes = {
  stats: () => `${BASE}/stats`,
  projects: () => `${BASE}/projects/`,
  createFromWizard: () => `${BASE}/projects/create-from-wizard`,
  project: (id: string) => `${BASE}/projects/${id}`,
  pause: (id: string) => `${BASE}/projects/${id}/pause`,
  resume: (id: string) => `${BASE}/projects/${id}/resume`,
  costEstimate: (id: string) => `${BASE}/projects/${id}/cost-estimate`,
  master: (id: string) => `${BASE}/projects/${id}/master`,
  validate: (id: string) => `${BASE}/projects/${id}/validate`,
  voices: () => `${BASE}/voices`,
  voicePreview: () => `${BASE}/voices/preview`,
  generateAll: (id: string) => `${BASE}/${id}/generate-all`,
  generateChapter: (id: string, chapterId: string) =>
    `${BASE}/${id}/chapters/${chapterId}/generate`,
  regenerateChapter: (id: string, chapterId: string) =>
    `${BASE}/${id}/chapters/${chapterId}/regenerate`,
  approveChapter: (id: string, chapterId: string) =>
    `${BASE}/${id}/chapters/${chapterId}/approve`,
  pronunciation: () => `${BASE}/pronunciation`,
  websocket: (id: string) => `/api/v1/ws/audiobook/${id}`,
};

// ---------------------------------------------------------------------------
// Query Keys
// ---------------------------------------------------------------------------

export const audiobookKeys = {
  all: ["audiobook"] as const,
  projects: (page?: number, pageSize?: number) =>
    [...audiobookKeys.all, "projects", { page, pageSize }] as const,
  project: (id: string) => [...audiobookKeys.all, "project", id] as const,
  voices: () => [...audiobookKeys.all, "voices"] as const,
  costEstimate: (projectId: string) =>
    [...audiobookKeys.all, "cost-estimate", projectId] as const,
  pronunciation: (projectId?: string) =>
    [...audiobookKeys.all, "pronunciation", projectId] as const,
  stats: () => [...audiobookKeys.all, "stats"] as const,
};

function onErrorToast(error: Error) {
  toast.error(extractApiError(error));
}

// ---------------------------------------------------------------------------
// Stats & Overview
// ---------------------------------------------------------------------------

export function useAudiobookStats() {
  return useQuery<AudiobookStats>({
    queryKey: audiobookKeys.stats(),
    queryFn: async () => {
      const { data } = await api.get(audiobookRoutes.stats());
      return data;
    },
  });
}

// ---------------------------------------------------------------------------
// Projects
// ---------------------------------------------------------------------------

export function useAudiobookProjects(page = 1, pageSize = 20) {
  return useQuery<PaginatedResponse<AudiobookProject>>({
    queryKey: audiobookKeys.projects(page, pageSize),
    queryFn: async () => {
      const { data } = await api.get(audiobookRoutes.projects(), {
        params: { page, per_page: pageSize },
      });
      return data;
    },
  });
}

export function useAudiobookProject(id: string) {
  return useQuery<AudiobookProjectDetail>({
    queryKey: audiobookKeys.project(id),
    queryFn: async () => {
      const { data } = await api.get(audiobookRoutes.project(id));
      return data;
    },
    enabled: !!id,
  });
}

function invalidateProjectLists(queryClient: ReturnType<typeof useQueryClient>) {
  queryClient.invalidateQueries({ queryKey: [...audiobookKeys.all, "projects"] });
  queryClient.invalidateQueries({ queryKey: audiobookKeys.stats() });
}

/** Body for POST /audiobooks/projects/ (ProjectCreateRequest). */
export function toProjectCreateBody(payload: CreateAudiobookProjectPayload) {
  return {
    book_id: payload.book_id,
    title: payload.title,
    narrator_voice_id: payload.voice_id,
    target_platform: payload.target_platform,
    output_format: payload.output_format,
    sample_rate: payload.sample_rate,
    bit_rate: payload.bit_rate,
    channels: payload.channels,
    narration_style: payload.narration_style,
  };
}

export function useCreateAudiobookProject() {
  const queryClient = useQueryClient();
  return useMutation<AudiobookProject, Error, CreateAudiobookProjectPayload>({
    mutationFn: async (payload) => {
      const { data } = await api.post(
        audiobookRoutes.projects(),
        toProjectCreateBody(payload),
      );
      return data;
    },
    onSuccess: () => invalidateProjectLists(queryClient),
    onError: onErrorToast,
  });
}

// Create from a manuscript via the wizard route (tier/voice/platform/budget)
export function useCreateAudiobookFromWizard() {
  const queryClient = useQueryClient();
  return useMutation<AudiobookProject, Error, AudiobookWizardCreateRequest>({
    mutationFn: async (request) => {
      const { data } = await api.post(audiobookRoutes.createFromWizard(), request);
      return data;
    },
    onSuccess: () => {
      invalidateProjectLists(queryClient);
      toast.success("Audiobook project created successfully");
    },
    onError: onErrorToast,
  });
}

export function useUpdateAudiobookProject(id: string) {
  const queryClient = useQueryClient();
  return useMutation<AudiobookProject, Error, UpdateAudiobookProjectPayload>({
    mutationFn: async (payload) => {
      const { data } = await api.patch(audiobookRoutes.project(id), payload);
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: audiobookKeys.project(id) });
      queryClient.invalidateQueries({ queryKey: audiobookKeys.costEstimate(id) });
      invalidateProjectLists(queryClient);
    },
    onError: onErrorToast,
  });
}

export function useDeleteAudiobookProject() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: async (projectId) => {
      await api.delete(audiobookRoutes.project(projectId));
    },
    onSuccess: () => invalidateProjectLists(queryClient),
    onError: onErrorToast,
  });
}

// ---------------------------------------------------------------------------
// Voices
// ---------------------------------------------------------------------------

interface VoiceApiItem {
  id: string;
  name: string;
  provider: string;
  gender?: string | null;
  accent?: string | null;
  language?: string;
  sample_audio_url?: string | null;
  cost_per_minute?: number | string | null;
}

/** GET /audiobooks/voices returns {items, total}; the UI works with Voice[]. */
export function toVoice(v: VoiceApiItem): Voice {
  return {
    id: v.id,
    name: v.name,
    provider: v.provider,
    gender: v.gender ?? "neutral",
    language: v.language ?? "en",
    accent: v.accent ?? undefined,
    sample_url: v.sample_audio_url ?? null,
    cost_per_minute:
      v.cost_per_minute === null || v.cost_per_minute === undefined
        ? undefined
        : Number(v.cost_per_minute),
  };
}

export function useVoices() {
  return useQuery<Voice[]>({
    queryKey: audiobookKeys.voices(),
    queryFn: async () => {
      const { data } = await api.get(audiobookRoutes.voices());
      return ((data?.items ?? []) as VoiceApiItem[]).map(toVoice);
    },
  });
}

export function useVoicePreview() {
  return useMutation<{ audio_url: string }, Error, { voice_id: string; text: string }>({
    mutationFn: async (payload) => {
      const { data } = await api.post(audiobookRoutes.voicePreview(), payload);
      return data;
    },
    onError: onErrorToast,
  });
}

// ---------------------------------------------------------------------------
// Generation
// ---------------------------------------------------------------------------

export function useGenerateChapter(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation<GenerationJob, Error, { chapter_id: string }>({
    mutationFn: async ({ chapter_id }) => {
      const { data } = await api.post(
        audiobookRoutes.generateChapter(projectId, chapter_id),
        {},
      );
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: audiobookKeys.project(projectId) });
    },
    onError: onErrorToast,
  });
}

// Whole-chapter regenerate (per-segment regenerate is not offered: 501 by design)
export function useRegenerateChapter(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation<GenerationJob, Error, { chapter_id: string }>({
    mutationFn: async ({ chapter_id }) => {
      const { data } = await api.post(
        audiobookRoutes.regenerateChapter(projectId, chapter_id),
        {},
      );
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: audiobookKeys.project(projectId) });
    },
    onError: onErrorToast,
  });
}

export function useGenerateAllChapters(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation<
    { jobs: GenerationJob[]; total_chapters: number; queued_count: number },
    Error,
    void
  >({
    mutationFn: async () => {
      const { data } = await api.post(audiobookRoutes.generateAll(projectId), {});
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: audiobookKeys.project(projectId) });
    },
    onError: onErrorToast,
  });
}

interface PauseResumeResponse {
  project_id: string;
  status: string;
  message: string;
}

// Pause ongoing generation
export function usePauseGeneration(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation<PauseResumeResponse, Error, void>({
    mutationFn: async () => {
      const { data } = await api.patch(audiobookRoutes.pause(projectId));
      return data;
    },
    onSuccess: (data) => {
      queryClient.invalidateQueries({ queryKey: audiobookKeys.project(projectId) });
      invalidateProjectLists(queryClient);
      toast.success(data?.message ?? "Generation paused");
    },
    onError: onErrorToast,
  });
}

// Resume paused generation
export function useResumeGeneration(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation<PauseResumeResponse, Error, void>({
    mutationFn: async () => {
      const { data } = await api.patch(audiobookRoutes.resume(projectId));
      return data;
    },
    onSuccess: (data) => {
      queryClient.invalidateQueries({ queryKey: audiobookKeys.project(projectId) });
      invalidateProjectLists(queryClient);
      toast.success(data?.message ?? "Generation resumed");
    },
    onError: onErrorToast,
  });
}

export function useApproveChapter(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation<
    AudiobookChapterSummary,
    Error,
    { chapter_id: string; approved?: boolean; review_notes?: string }
  >({
    mutationFn: async ({ chapter_id, approved = true, review_notes }) => {
      const { data } = await api.patch(
        audiobookRoutes.approveChapter(projectId, chapter_id),
        { approved, review_notes },
      );
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: audiobookKeys.project(projectId) });
    },
    onError: onErrorToast,
  });
}

// ---------------------------------------------------------------------------
// Mastering & validation
// ---------------------------------------------------------------------------

export function useMasterAudiobook(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation<{ job_id: string; status: string; project_id: string }, Error, void>({
    mutationFn: async () => {
      // MasterRequest: every field has a server-side default.
      const { data } = await api.post(audiobookRoutes.master(projectId), {});
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: audiobookKeys.project(projectId) });
    },
    onError: onErrorToast,
  });
}

export function useValidateAudiobook(projectId: string) {
  return useMutation<ACXValidationResult, Error, void>({
    mutationFn: async () => {
      const { data } = await api.post(audiobookRoutes.validate(projectId));
      return data;
    },
    onError: onErrorToast,
  });
}

// ---------------------------------------------------------------------------
// Pronunciation
// ---------------------------------------------------------------------------

export function usePronunciationDict(projectId?: string) {
  return useQuery<PronunciationEntry[]>({
    queryKey: audiobookKeys.pronunciation(projectId),
    queryFn: async () => {
      const params = projectId ? { project_id: projectId } : {};
      const { data } = await api.get(audiobookRoutes.pronunciation(), { params });
      return data?.items ?? [];
    },
  });
}

export function useAddPronunciation() {
  const queryClient = useQueryClient();
  return useMutation<
    PronunciationEntry,
    Error,
    { word: string; phonetic: string; audiobook_project_id?: string; context?: string }
  >({
    mutationFn: async (payload) => {
      const { data } = await api.post(audiobookRoutes.pronunciation(), payload);
      return data;
    },
    onSuccess: (_data, variables) => {
      queryClient.invalidateQueries({
        queryKey: audiobookKeys.pronunciation(variables.audiobook_project_id),
      });
    },
    onError: onErrorToast,
  });
}

// ---------------------------------------------------------------------------
// Cost Estimate
// ---------------------------------------------------------------------------

export function useCostEstimate(projectId: string) {
  return useQuery<CostEstimate>({
    queryKey: audiobookKeys.costEstimate(projectId),
    queryFn: async () => {
      const { data } = await api.get(audiobookRoutes.costEstimate(projectId));
      return data;
    },
    enabled: !!projectId,
  });
}

// ---------------------------------------------------------------------------
// WebSocket
// ---------------------------------------------------------------------------

export function useAudiobookWebSocket(projectId: string) {
  const [lastEvent, setLastEvent] = useState<AudiobookWSEvent | null>(null);
  const [connected, setConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);
  const queryClient = useQueryClient();
  const updateGenerationProgress = useAudiobookStudioStore(
    (s) => s.updateGenerationProgress,
  );

  const connect = useCallback(() => {
    if (!projectId) return;

    const baseUrl = (
      process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"
    ).replace(/^http/, "ws");
    const token = typeof window !== "undefined"
      ? localStorage.getItem("access_token")
      : null;

    const ws = new WebSocket(
      `${baseUrl}${audiobookRoutes.websocket(projectId)}?token=${encodeURIComponent(token ?? "")}`,
    );
    wsRef.current = ws;

    ws.onopen = () => setConnected(true);
    ws.onclose = () => setConnected(false);

    ws.onmessage = (event) => {
      try {
        const parsed: AudiobookWSEvent = JSON.parse(event.data);
        setLastEvent(parsed);

        if (parsed.type === "chapter_generation_progress") {
          updateGenerationProgress(
            parsed.chapter_id,
            parsed.percent,
            parsed.stage,
          );
        }

        if (
          parsed.type === "chapter_generation_complete" ||
          parsed.type === "mastering_complete"
        ) {
          queryClient.invalidateQueries({
            queryKey: audiobookKeys.project(projectId),
          });
        }
      } catch {
        // ignore malformed messages
      }
    };
  }, [projectId, queryClient, updateGenerationProgress]);

  useEffect(() => {
    connect();
    return () => {
      wsRef.current?.close();
    };
  }, [connect]);

  const send = useCallback((message: Record<string, unknown>) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify(message));
    }
  }, []);

  return { lastEvent, connected, send };
}
