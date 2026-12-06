"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { EstimateParams, Expense, ExpenseInput, ExpenseList, QuarterlyEstimates } from "./types";

export type * from "./types";

const API_PREFIX = "/api/v1/tax";

export const taxKeys = {
  all: ["tax"] as const,
  categories: () => [...taxKeys.all, "categories"] as const,
  expenses: (year: number) => [...taxKeys.all, "expenses", year] as const,
  estimates: (p: EstimateParams) => [...taxKeys.all, "estimates", p] as const,
};

function estimateQuery(p: EstimateParams): Record<string, string | number> {
  const params: Record<string, string | number> = { tax_year: p.tax_year, currency: p.currency };
  if (p.assumed_rate) params.assumed_rate = p.assumed_rate;
  return params;
}

export function useExpenseCategories() {
  return useQuery<string[]>({
    queryKey: taxKeys.categories(),
    queryFn: async () => (await api.get(`${API_PREFIX}/expense-categories`)).data.categories,
    staleTime: Infinity,
  });
}

export function useExpenses(taxYear: number) {
  return useQuery<ExpenseList>({
    queryKey: taxKeys.expenses(taxYear),
    queryFn: async () => (await api.get(`${API_PREFIX}/expenses`, { params: { tax_year: taxYear } })).data,
  });
}

export function useQuarterlyEstimates(params: EstimateParams) {
  return useQuery<QuarterlyEstimates>({
    queryKey: taxKeys.estimates(params),
    queryFn: async () => (await api.get(`${API_PREFIX}/estimates`, { params: estimateQuery(params) })).data,
  });
}

export function useCreateExpense() {
  const queryClient = useQueryClient();
  return useMutation<Expense, Error, ExpenseInput>({
    mutationFn: async (body) => (await api.post(`${API_PREFIX}/expenses`, body)).data,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: taxKeys.all }),
  });
}

export function useDeleteExpense() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: async (id) => {
      await api.delete(`${API_PREFIX}/expenses/${id}`);
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: taxKeys.all }),
  });
}

/** Download the estimates CSV through the authenticated client. */
export async function downloadEstimatesCsv(params: EstimateParams): Promise<void> {
  const response = await api.get(`${API_PREFIX}/estimates/export.csv`, {
    params: estimateQuery(params),
    responseType: "blob",
  });
  const blob = response.data instanceof Blob ? response.data : new Blob([response.data], { type: "text/csv" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `estimated-tax-${params.tax_year}-${params.currency}.csv`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
