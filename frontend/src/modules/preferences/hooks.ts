"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";

// ─── Types ──────────────────────────────────────────────────────────────────

export type Theme = "light" | "dark" | "system";
export type Language = "en" | "es" | "de";
export type DateFormat = "MMM d, yyyy" | "MM/dd/yyyy" | "dd/MM/yyyy" | "yyyy-MM-dd";
export type FavoriteType = "book" | "project" | "page";

export interface Preferences {
  theme: Theme;
  language: Language;
  default_landing_page: string;
  date_format: DateFormat;
  updated_at: string | null;
}

export interface Favorite {
  id: string;
  item_type: FavoriteType;
  item_id: string;
  label: string;
  href: string;
  created_at: string | null;
}

export type OnboardingStatus = "not_started" | "in_progress" | "completed" | "skipped";
export type OnboardingStep = "welcome" | "project" | "kdp" | "ai";

export interface OnboardingState {
  status: OnboardingStatus;
  step: OnboardingStep | null;
  project_id: string | null;
}

export const PREFERENCES_URL = "/api/v1/preferences";
export const FAVORITES_URL = "/api/v1/preferences/favorites";
export const ONBOARDING_URL = "/api/v1/preferences/onboarding";

export const preferenceKeys = {
  preferences: ["preferences"] as const,
  favorites: ["preferences", "favorites"] as const,
  favorite: (type: FavoriteType, id: string) => ["preferences", "favorites", type, id] as const,
  onboarding: ["preferences", "onboarding"] as const,
};

// ─── Preferences ────────────────────────────────────────────────────────────

export function usePreferences(enabled = true) {
  return useQuery({
    queryKey: preferenceKeys.preferences,
    queryFn: async () => (await api.get<Preferences>(PREFERENCES_URL)).data,
    enabled,
  });
}

export function useUpdatePreferences() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (changes: Partial<Omit<Preferences, "updated_at">>) =>
      (await api.patch<Preferences>(PREFERENCES_URL, changes)).data,
    onSuccess: (data) => {
      qc.setQueryData(preferenceKeys.preferences, data);
    },
  });
}

// ─── Favorites ──────────────────────────────────────────────────────────────

export function useFavorites() {
  return useQuery({
    queryKey: preferenceKeys.favorites,
    queryFn: async () => (await api.get<Favorite[]>(FAVORITES_URL)).data,
  });
}

export function useFavoriteLookup(itemType: FavoriteType, itemId: string) {
  return useQuery({
    queryKey: preferenceKeys.favorite(itemType, itemId),
    queryFn: async () =>
      (
        await api.get<{ pinned: boolean; favorite: Favorite | null }>(`${FAVORITES_URL}/lookup`, {
          params: { item_type: itemType, item_id: itemId },
        })
      ).data,
    enabled: !!itemId,
  });
}

export function useAddFavorite() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: { item_type: FavoriteType; item_id: string; label?: string }) =>
      (await api.post<Favorite>(FAVORITES_URL, body)).data,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: preferenceKeys.favorites });
    },
  });
}

export function useRemoveFavorite() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (favoriteId: string) => {
      await api.delete(`${FAVORITES_URL}/${favoriteId}`);
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: preferenceKeys.favorites });
    },
  });
}

// ─── Onboarding ─────────────────────────────────────────────────────────────

export function useOnboardingState() {
  return useQuery({
    queryKey: preferenceKeys.onboarding,
    queryFn: async () => (await api.get<OnboardingState>(ONBOARDING_URL)).data,
    retry: false,
  });
}

export function useSaveOnboardingState() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: {
      status: Exclude<OnboardingStatus, "not_started">;
      step?: OnboardingStep | null;
      project_id?: string | null;
    }) => (await api.put<OnboardingState>(ONBOARDING_URL, body)).data,
    onSuccess: (data) => {
      qc.setQueryData(preferenceKeys.onboarding, data);
    },
  });
}
