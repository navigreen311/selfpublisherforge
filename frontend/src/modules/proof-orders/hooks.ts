"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type {
  CreateProofOrderPayload,
  PrintExport,
  ProofOrderDetail,
  ProofOrderSummary,
  VendorInfo,
} from "./types";

export type * from "./types";

const API = "/api/v1/proof-orders";

export const proofOrderKeys = {
  all: ["proof-orders"] as const,
  list: () => [...proofOrderKeys.all, "list"] as const,
  detail: (id: string) => [...proofOrderKeys.all, "detail", id] as const,
  exports: () => [...proofOrderKeys.all, "print-exports"] as const,
  vendor: () => [...proofOrderKeys.all, "vendor"] as const,
};

export function useProofVendor() {
  return useQuery<VendorInfo>({
    queryKey: proofOrderKeys.vendor(),
    queryFn: async () => (await api.get(`${API}/vendor`)).data,
  });
}

export function useProofOrders() {
  return useQuery<ProofOrderSummary[]>({
    queryKey: proofOrderKeys.list(),
    queryFn: async () => (await api.get(API)).data,
  });
}

export function usePrintExports(enabled = true) {
  return useQuery<PrintExport[]>({
    queryKey: proofOrderKeys.exports(),
    queryFn: async () => (await api.get(`${API}/print-exports`)).data,
    enabled,
  });
}

export function useProofOrder(id: string) {
  return useQuery<ProofOrderDetail>({
    queryKey: proofOrderKeys.detail(id),
    queryFn: async () => (await api.get(`${API}/${id}`)).data,
    enabled: Boolean(id),
  });
}

function useOrderMutation<TVars>(request: (vars: TVars) => Promise<ProofOrderDetail>) {
  const queryClient = useQueryClient();
  return useMutation<ProofOrderDetail, unknown, TVars>({
    mutationFn: request,
    onSuccess: (order) => {
      queryClient.setQueryData(proofOrderKeys.detail(order.id), order);
      queryClient.invalidateQueries({ queryKey: proofOrderKeys.list() });
    },
  });
}

export function useCreateProofOrder() {
  return useOrderMutation<CreateProofOrderPayload>(async (payload) => (await api.post(API, payload)).data);
}

export function useQuoteProofOrder() {
  return useOrderMutation<string>(async (id) => (await api.post(`${API}/${id}/quote`)).data);
}

export function useSubmitProofOrder() {
  return useOrderMutation<{ id: string; confirm_total: string; currency: string }>(
    async ({ id, ...body }) => (await api.post(`${API}/${id}/submit`, body)).data,
  );
}

export function useCancelProofOrder() {
  return useOrderMutation<string>(async (id) => (await api.post(`${API}/${id}/cancel`)).data);
}

export function useRefreshProofOrder() {
  return useOrderMutation<string>(async (id) => (await api.post(`${API}/${id}/refresh`)).data);
}

export function useMarkProofOrderDelivered() {
  return useOrderMutation<string>(async (id) => (await api.post(`${API}/${id}/mark-delivered`)).data);
}
