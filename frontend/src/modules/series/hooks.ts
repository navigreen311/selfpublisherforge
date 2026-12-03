"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type {
  CandidateBook,
  ReadThroughResponse,
  SeriesBooksResponse,
  SeriesListResponse,
} from "./types";

export type * from "./types";

const API_PREFIX = "/api/v1/series";

export const seriesKeys = {
  all: ["series-analytics"] as const,
  list: (windowDays: number) => [...seriesKeys.all, "list", windowDays] as const,
  readThrough: (id: string, windowDays: number, windows: number) =>
    [...seriesKeys.all, "read-through", id, windowDays, windows] as const,
  candidates: () => [...seriesKeys.all, "candidates"] as const,
};

export function useSeriesList(windowDays: number) {
  return useQuery<SeriesListResponse>({
    queryKey: seriesKeys.list(windowDays),
    queryFn: async () => {
      const { data } = await api.get(API_PREFIX, { params: { window_days: windowDays } });
      return data;
    },
  });
}

export function useReadThrough(seriesId: string | null, windowDays: number, windows: number) {
  return useQuery<ReadThroughResponse>({
    queryKey: seriesKeys.readThrough(seriesId ?? "", windowDays, windows),
    enabled: !!seriesId,
    queryFn: async () => {
      const { data } = await api.get(`${API_PREFIX}/${seriesId}/read-through`, {
        params: { window_days: windowDays, windows },
      });
      return data;
    },
  });
}

export function useCandidateBooks(enabled: boolean) {
  return useQuery<CandidateBook[]>({
    queryKey: seriesKeys.candidates(),
    enabled,
    queryFn: async () => {
      const { data } = await api.get(`${API_PREFIX}/candidate-books`);
      return data.items;
    },
  });
}

export function useSetSeriesBooks(seriesId: string) {
  const queryClient = useQueryClient();
  return useMutation<SeriesBooksResponse, Error, string[]>({
    mutationFn: async (bookIds) => {
      const { data } = await api.put(`${API_PREFIX}/${seriesId}/books`, { book_ids: bookIds });
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: seriesKeys.all });
    },
  });
}
