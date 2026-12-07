"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { projectKeys } from "./hooks";
import type { Project } from "./types";

// ---------------------------------------------------------------------------
// Bulk operations on projects (P-26) -- /api/v1/bulk/projects/*
// ---------------------------------------------------------------------------
//
// The backend authorises every item on its own and answers 200 with a result
// per item: some may succeed while others fail (`not_found` covers ids that
// are missing, deleted or in another org; `forbidden` a role that may not).

export interface BulkItemResult {
  project_id: string;
  ok: boolean;
  code: string;
  message: string | null;
}

export interface BulkResult {
  action: "status" | "tag" | "delete";
  requested: number;
  succeeded: number;
  failed: number;
  results: BulkItemResult[];
}

export type BulkExportFormat = "csv" | "json";

export interface BulkExportResult {
  filename: string;
  exported: number | null;
  failed: number | null;
}

const BULK_URL = "/api/v1/bulk/projects";

function useBulkMutation<TVars>(path: string) {
  const queryClient = useQueryClient();
  return useMutation<BulkResult, Error, TVars>({
    mutationFn: async (vars) => {
      const { data } = await api.post<BulkResult>(`${BULK_URL}/${path}`, vars);
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: projectKeys.all });
    },
  });
}

export function useBulkStatus() {
  return useBulkMutation<{ project_ids: string[]; status: Project["status"] }>("status");
}

export function useBulkTags() {
  return useBulkMutation<{ project_ids: string[]; add?: string[]; remove?: string[] }>("tags");
}

export function useBulkDelete() {
  return useBulkMutation<{ project_ids: string[] }>("delete");
}

function headerCount(headers: Record<string, unknown>, name: string): number | null {
  const raw = headers[name];
  if (raw === undefined || raw === null || raw === "") return null;
  const n = Number(raw);
  return Number.isFinite(n) ? n : null;
}

/** Hand a Blob to the browser as a file download. */
export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/**
 * Download a CSV/JSON file of the selected projects. The file comes from the
 * server; nothing is generated client-side. The exported/failed counts are
 * read from X-Bulk-* headers when the browser is allowed to see them.
 */
export function useBulkExport() {
  return useMutation<BulkExportResult, Error, { project_ids: string[]; format: BulkExportFormat }>({
    mutationFn: async (vars) => {
      const response = await api.post(`${BULK_URL}/export`, vars, { responseType: "blob" });
      const stamp = new Date().toISOString().slice(0, 19).replace(/[-:T]/g, "");
      const filename = `projects-${stamp}.${vars.format}`;
      const headers = (response.headers ?? {}) as Record<string, unknown>;
      saveBlob(response.data as Blob, filename);
      return {
        filename,
        exported: headerCount(headers, "x-bulk-exported"),
        failed: headerCount(headers, "x-bulk-failed"),
      };
    },
  });
}
