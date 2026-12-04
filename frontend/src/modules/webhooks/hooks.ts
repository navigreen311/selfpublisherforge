import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type {
  WebhookDeliveryDetail,
  WebhookDeliveryPage,
  WebhookEndpoint,
  WebhookEndpointCreate,
  WebhookEndpointUpdate,
  WebhookEndpointWithSecret,
  WebhookEventType,
  WebhookTestResult,
} from "./types";

const BASE = "/api/v1/webhooks";

export const webhookKeys = {
  all: ["webhooks"] as const,
  endpoints: () => [...webhookKeys.all, "endpoints"] as const,
  eventTypes: () => [...webhookKeys.all, "event-types"] as const,
  deliveries: (endpointId: string) => [...webhookKeys.all, "deliveries", endpointId] as const,
  delivery: (deliveryId: string) => [...webhookKeys.all, "delivery", deliveryId] as const,
};

export function useWebhookEndpoints() {
  return useQuery({
    queryKey: webhookKeys.endpoints(),
    queryFn: async () => (await api.get<WebhookEndpoint[]>(`${BASE}/endpoints`)).data,
  });
}

export function useWebhookEventTypes() {
  return useQuery({
    queryKey: webhookKeys.eventTypes(),
    queryFn: async () => (await api.get<WebhookEventType[]>(`${BASE}/event-types`)).data,
    staleTime: 60 * 60 * 1000,
  });
}

export function useCreateWebhookEndpoint() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: WebhookEndpointCreate) =>
      (await api.post<WebhookEndpointWithSecret>(`${BASE}/endpoints`, body)).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: webhookKeys.endpoints() }),
  });
}

export function useUpdateWebhookEndpoint() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ id, data }: { id: string; data: WebhookEndpointUpdate }) =>
      (await api.patch<WebhookEndpoint>(`${BASE}/endpoints/${id}`, data)).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: webhookKeys.endpoints() }),
  });
}

export function useDeleteWebhookEndpoint() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (id: string) => {
      await api.delete(`${BASE}/endpoints/${id}`);
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: webhookKeys.endpoints() }),
  });
}

export function useRotateWebhookSecret() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ id, overlapHours }: { id: string; overlapHours: number }) =>
      (
        await api.post<WebhookEndpointWithSecret>(`${BASE}/endpoints/${id}/rotate-secret`, {
          overlap_hours: overlapHours,
        })
      ).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: webhookKeys.endpoints() }),
  });
}

export function useSendWebhookTest() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (id: string) =>
      (await api.post<WebhookTestResult>(`${BASE}/endpoints/${id}/test`)).data,
    onSuccess: (_data, id) => qc.invalidateQueries({ queryKey: webhookKeys.deliveries(id) }),
  });
}

export function useWebhookDeliveries(endpointId: string | null, status?: string) {
  return useQuery({
    queryKey: [...webhookKeys.deliveries(endpointId ?? ""), status ?? "all"],
    queryFn: async () =>
      (
        await api.get<WebhookDeliveryPage>(`${BASE}/endpoints/${endpointId}/deliveries`, {
          params: { limit: 50, ...(status ? { status } : {}) },
        })
      ).data,
    enabled: Boolean(endpointId),
    // Deliveries happen in the background worker; keep the log fresh while open.
    refetchInterval: 10_000,
  });
}

export function useWebhookDelivery(deliveryId: string | null) {
  return useQuery({
    queryKey: webhookKeys.delivery(deliveryId ?? ""),
    queryFn: async () =>
      (await api.get<WebhookDeliveryDetail>(`${BASE}/deliveries/${deliveryId}`)).data,
    enabled: Boolean(deliveryId),
  });
}
