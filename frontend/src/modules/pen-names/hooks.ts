"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { projectKeys } from "@/modules/projects/hooks";

// ---------------------------------------------------------------------------
// Pen names (P-20) -- /api/v1/pen-names
// ---------------------------------------------------------------------------

export interface PenName {
  id: string;
  name: string;
  bio: string | null;
  photo_url: string | null;
  website: string | null;
  is_default: boolean;
  active: boolean;
  project_count: number;
  created_at: string;
  updated_at: string;
}

export interface PenNameList {
  pen_names: PenName[];
  total: number;
  default_pen_name_id: string | null;
}

export interface PenNameInput {
  name: string;
  bio?: string | null;
  photo_url?: string | null;
  website?: string | null;
  is_default?: boolean;
}

export interface RevenueByCurrency {
  currency: string;
  /** Decimal string, e.g. "14.75". */
  net_revenue: string;
  record_count: number;
}

export interface PenNameAnalytics {
  pen_name_id: string;
  name: string;
  project_count: number;
  book_count: number;
  revenue: RevenueByCurrency[];
  revenue_basis: string;
}

export interface PenNameAnalyticsList {
  items: PenNameAnalytics[];
  revenue_basis: string;
}

/** A project blocking a delete (409 PEN_NAME_IN_USE `error.details`). */
export interface PenNameInUseProject {
  project_id: string;
  title: string;
}

export interface DeletePenNameVars {
  id: string;
  reassignTo?: string;
  unassign?: boolean;
}

const PEN_NAMES_URL = "/api/v1/pen-names/";

export const penNameKeys = {
  all: ["pen-names"] as const,
  list: () => [...penNameKeys.all, "list"] as const,
  analytics: () => [...penNameKeys.all, "analytics"] as const,
};

/**
 * The projects listed in a 409 PEN_NAME_IN_USE refusal, or null when the
 * error is something else.
 */
export function penNameInUseProjects(error: unknown): PenNameInUseProject[] | null {
  const data = (error as { response?: { status?: number; data?: unknown } } | null)?.response;
  if (!data || data.status !== 409) return null;
  const body = data.data as { error?: { code?: string; details?: PenNameInUseProject[] } } | undefined;
  if (body?.error?.code !== "PEN_NAME_IN_USE") return null;
  return body.error.details ?? [];
}

export function usePenNames() {
  return useQuery<PenNameList>({
    queryKey: penNameKeys.list(),
    queryFn: async () => (await api.get<PenNameList>(PEN_NAMES_URL)).data,
  });
}

export function usePenNameAnalytics() {
  return useQuery<PenNameAnalyticsList>({
    queryKey: penNameKeys.analytics(),
    queryFn: async () => (await api.get<PenNameAnalyticsList>(`${PEN_NAMES_URL}analytics`)).data,
  });
}

function useInvalidatePenNames() {
  const queryClient = useQueryClient();
  return () => {
    queryClient.invalidateQueries({ queryKey: penNameKeys.all });
    queryClient.invalidateQueries({ queryKey: projectKeys.all });
  };
}

export function useCreatePenName() {
  const invalidate = useInvalidatePenNames();
  return useMutation<PenName, Error, PenNameInput>({
    mutationFn: async (input) => (await api.post<PenName>(PEN_NAMES_URL, input)).data,
    onSuccess: invalidate,
  });
}

export function useUpdatePenName() {
  const invalidate = useInvalidatePenNames();
  return useMutation<PenName, Error, { id: string; data: Partial<PenNameInput> }>({
    mutationFn: async ({ id, data }) => (await api.patch<PenName>(`${PEN_NAMES_URL}${id}`, data)).data,
    onSuccess: invalidate,
  });
}

export function useSetDefaultPenName() {
  const invalidate = useInvalidatePenNames();
  return useMutation<{ default_pen_name_id: string | null }, Error, string | null>({
    mutationFn: async (penNameId) =>
      (await api.put<{ default_pen_name_id: string | null }>(`${PEN_NAMES_URL}default`, { pen_name_id: penNameId })).data,
    onSuccess: invalidate,
  });
}

export function useDeletePenName() {
  const invalidate = useInvalidatePenNames();
  return useMutation<unknown, Error, DeletePenNameVars>({
    mutationFn: async ({ id, reassignTo, unassign }) => {
      const params: Record<string, string> = {};
      if (reassignTo) params.reassign_to = reassignTo;
      if (unassign) params.unassign = "true";
      return (await api.delete(`${PEN_NAMES_URL}${id}`, { params })).data;
    },
    onSuccess: invalidate,
  });
}
