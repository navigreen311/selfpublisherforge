// Outbound webhooks (P-06). Mirrors backend/app/modules/webhooks/schemas.py.

export type EndpointStatus = "active" | "inactive" | "disabled";
export type DeliveryStatus = "pending" | "succeeded" | "failed" | "cancelled";

export interface WebhookEndpoint {
  id: string;
  url: string;
  description: string | null;
  event_types: string[];
  is_active: boolean;
  status: EndpointStatus;
  consecutive_failures: number;
  disabled_at: string | null;
  disabled_reason: string | null;
  last_delivery_at: string | null;
  last_response_code: number | null;
  secret_rotated_at: string | null;
  previous_secret_expires_at: string | null;
  created_at: string;
  updated_at: string | null;
}

/** Returned only by create and rotate-secret: the one time the secret is shown. */
export interface WebhookEndpointWithSecret extends WebhookEndpoint {
  secret: string;
}

export interface WebhookEndpointCreate {
  url: string;
  event_types: string[];
  description?: string | null;
}

export interface WebhookEndpointUpdate {
  url?: string;
  event_types?: string[];
  description?: string | null;
  is_active?: boolean;
}

export interface WebhookEventType {
  type: string;
  description: string;
  emitted_by: string;
  payload: Record<string, string>;
}

export interface WebhookDelivery {
  id: string;
  endpoint_id: string;
  event_id: string;
  event_type: string;
  is_test: boolean;
  status: DeliveryStatus;
  attempt_count: number;
  max_attempts: number;
  next_attempt_at: string | null;
  last_status_code: number | null;
  last_error: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface WebhookAttempt {
  id: string;
  attempt_number: number;
  success: boolean;
  status_code: number | null;
  latency_ms: number | null;
  response_body: string | null;
  error: string | null;
  request_url: string;
  created_at: string;
}

export interface WebhookDeliveryDetail extends WebhookDelivery {
  payload: Record<string, unknown>;
  attempts: WebhookAttempt[];
}

export interface WebhookDeliveryPage {
  items: WebhookDelivery[];
  total: number;
  limit: number;
  offset: number;
}

export interface WebhookTestResult {
  delivery_id: string;
  event_id: string;
  status: DeliveryStatus;
  message: string;
}
