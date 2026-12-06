"use client";

import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type {
  Project,
  BookSummary,
  CreateProjectData,
  UpdateProjectData,
} from "./types";

export type * from "./types";

// ---------------------------------------------------------------------------
// Query Keys
// ---------------------------------------------------------------------------

export const projectKeys = {
  all: ["projects"] as const,
  list: (filters?: { status?: string; search?: string }) =>
    [...projectKeys.all, "list", filters] as const,
  detail: (id: string) => [...projectKeys.all, "detail", id] as const,
};

// ---------------------------------------------------------------------------
// Wire format
// ---------------------------------------------------------------------------
//
// These hooks used to call /api/v1/books, which listed books (or, before
// FX-05, three hard-coded sample books) rather than projects, and had no
// POST/PATCH/DELETE at all. Projects live at /api/v1/projects/. The backend
// names the kind `project_type` and wraps the list in `{ projects, total }`;
// the mappers below give the pages the `Project` shape they already use.

/** A project as /api/v1/projects returns it. */
export interface ApiProject
  extends Omit<Project, "type" | "settings" | "pen_name_id" | "books"> {
  project_type: Project["type"];
  settings?: Record<string, unknown> | null;
  pen_name_id?: string | null;
  books?: BookSummary[];
  organization_id?: string;
}

export interface ApiProjectList {
  projects: ApiProject[];
  total: number;
}

export function toProject(raw: ApiProject): Project {
  const { project_type, ...rest } = raw;
  return {
    ...rest,
    type: project_type,
    settings: raw.settings ?? null,
    pen_name_id: raw.pen_name_id ?? null,
    books: raw.books ?? [],
    tags: raw.tags ?? [],
  };
}

/** The backend reads `project_type`; it also accepts `type`, but say what we mean. */
function toApiPayload<T extends { type?: Project["type"] }>(data: T) {
  const { type, ...rest } = data;
  return type === undefined ? rest : { ...rest, project_type: type };
}

const PROJECTS_URL = "/api/v1/projects/";

// ---------------------------------------------------------------------------
// Hooks
// ---------------------------------------------------------------------------

export function useProjects(filters?: { status?: string; search?: string }) {
  return useQuery<Project[]>({
    queryKey: projectKeys.list(filters),
    queryFn: async () => {
      const params: Record<string, string> = {};
      if (filters?.status && filters.status !== "all") {
        params.status = filters.status;
      }
      if (filters?.search) {
        params.search = filters.search;
      }
      const { data } = await api.get<ApiProjectList>(PROJECTS_URL, { params });
      return (data.projects ?? []).map(toProject);
    },
  });
}

export function useProject(id: string) {
  return useQuery<Project>({
    queryKey: projectKeys.detail(id),
    queryFn: async () => {
      const { data } = await api.get<ApiProject>(`${PROJECTS_URL}${id}`);
      return toProject(data);
    },
    enabled: !!id,
  });
}

export function useCreateProject() {
  const queryClient = useQueryClient();
  return useMutation<Project, Error, CreateProjectData>({
    mutationFn: async (project) => {
      const { data } = await api.post<ApiProject>(PROJECTS_URL, toApiPayload(project));
      return toProject(data);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: projectKeys.all });
    },
  });
}

export function useUpdateProject() {
  const queryClient = useQueryClient();
  return useMutation<Project, Error, { id: string; data: UpdateProjectData }>({
    mutationFn: async ({ id, data: updateData }) => {
      const { data } = await api.patch<ApiProject>(
        `${PROJECTS_URL}${id}`,
        toApiPayload(updateData)
      );
      return toProject(data);
    },
    onSuccess: (_data, variables) => {
      queryClient.invalidateQueries({ queryKey: projectKeys.all });
      queryClient.invalidateQueries({
        queryKey: projectKeys.detail(variables.id),
      });
    },
  });
}

export function useDeleteProject() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: async (id) => {
      await api.delete(`${PROJECTS_URL}${id}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: projectKeys.all });
    },
  });
}
