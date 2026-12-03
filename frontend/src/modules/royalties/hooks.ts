"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type {
  BookBreakdownResponse,
  PlatformBreakdownResponse,
  RoyaltyImportRequest,
  RoyaltyImportResult,
  RoyaltySummary,
  RoyaltyWindowParams,
} from "./types";

export type * from "./types";

const API_PREFIX = "/api/v1/royalties";

export const royaltyKeys = {
  all: ["royalties"] as const,
  summary: (w: RoyaltyWindowParams) => [...royaltyKeys.all, "summary", w] as const,
  books: (w: RoyaltyWindowParams) => [...royaltyKeys.all, "books", w] as const,
  platforms: (w: RoyaltyWindowParams) => [...royaltyKeys.all, "platforms", w] as const,
};

function windowParams(w: RoyaltyWindowParams): Record<string, string> {
  const params: Record<string, string> = {};
  if (w.start) params.start = w.start;
  if (w.end) params.end = w.end;
  return params;
}

export function useRoyaltySummary(w: RoyaltyWindowParams = {}) {
  return useQuery<RoyaltySummary>({
    queryKey: royaltyKeys.summary(w),
    queryFn: async () => (await api.get(`${API_PREFIX}/summary`, { params: windowParams(w) })).data,
  });
}

export function useBookBreakdown(w: RoyaltyWindowParams = {}) {
  return useQuery<BookBreakdownResponse>({
    queryKey: royaltyKeys.books(w),
    queryFn: async () => (await api.get(`${API_PREFIX}/breakdown/books`, { params: windowParams(w) })).data,
  });
}

export function usePlatformBreakdown(w: RoyaltyWindowParams = {}) {
  return useQuery<PlatformBreakdownResponse>({
    queryKey: royaltyKeys.platforms(w),
    queryFn: async () => (await api.get(`${API_PREFIX}/breakdown/platforms`, { params: windowParams(w) })).data,
  });
}

export function useImportRoyaltyReport() {
  const queryClient = useQueryClient();
  return useMutation<RoyaltyImportResult, Error, RoyaltyImportRequest>({
    mutationFn: async (body) => (await api.post(`${API_PREFIX}/import`, body)).data,
    onSuccess: () => {
      // Royalty rows feed the tax estimates and the forecast as well.
      queryClient.invalidateQueries({ queryKey: royaltyKeys.all });
      queryClient.invalidateQueries({ queryKey: ["tax"] });
      queryClient.invalidateQueries({ queryKey: ["forecast"] });
    },
  });
}

/** Format a decimal-string amount in its currency without float rounding surprises. */
export function formatMoney(amount: string | number | null | undefined, currency: string): string {
  if (amount === null || amount === undefined || amount === "") return "—";
  const value = typeof amount === "number" ? amount : Number(amount);
  if (!Number.isFinite(value)) return String(amount);
  try {
    return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(value);
  } catch {
    return `${value.toFixed(2)} ${currency}`;
  }
}
