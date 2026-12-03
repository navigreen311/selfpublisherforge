"use client";

import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { BookForecasts, ForecastParams, PortfolioForecast } from "./types";

export type * from "./types";

const API_PREFIX = "/api/v1/forecast";

export const forecastKeys = {
  all: ["forecast"] as const,
  portfolio: (p: ForecastParams) => [...forecastKeys.all, "portfolio", p] as const,
  books: (p: ForecastParams) => [...forecastKeys.all, "books", p] as const,
};

export function usePortfolioForecast(params: ForecastParams) {
  return useQuery<PortfolioForecast>({
    queryKey: forecastKeys.portfolio(params),
    queryFn: async () => (await api.get(`${API_PREFIX}/portfolio`, { params })).data,
  });
}

export function useBookForecasts(params: ForecastParams) {
  return useQuery<BookForecasts>({
    queryKey: forecastKeys.books(params),
    queryFn: async () => (await api.get(`${API_PREFIX}/books`, { params })).data,
  });
}
