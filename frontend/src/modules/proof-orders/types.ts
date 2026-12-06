/** Mirrors backend/app/modules/proof_orders/schemas.py. Money is a decimal string. */

export type ProofOrderStatus =
  | "draft"
  | "submitted"
  | "in_production"
  | "shipped"
  | "delivered"
  | "cancelled"
  | "failed";

export type ShippingLevel = "MAIL" | "PRIORITY_MAIL" | "GROUND" | "EXPEDITED" | "EXPRESS";

export const SHIPPING_LEVELS: ShippingLevel[] = ["MAIL", "PRIORITY_MAIL", "GROUND", "EXPEDITED", "EXPRESS"];

export interface ShippingAddress {
  name: string;
  street1: string;
  street2?: string | null;
  city: string;
  state_code?: string | null;
  postcode: string;
  country_code: string;
  phone_number: string;
  email: string;
}

export interface Quote {
  currency: string;
  subtotal: string;
  shipping: string;
  tax: string;
  total: string;
  quoted_at: string;
  expires_at: string;
}

export interface StatusEvent {
  from_status: ProofOrderStatus | null;
  to_status: ProofOrderStatus;
  occurred_at: string;
  source: "user" | "vendor" | "system";
  detail: string | null;
}

export interface ProofOrderSummary {
  id: string;
  book_id: string;
  book_title: string | null;
  export_job_id: string | null;
  vendor: string;
  status: ProofOrderStatus;
  quantity: number;
  shipping_level: ShippingLevel;
  quote: Quote | null;
  vendor_order_id: string | null;
  failure_reason: string | null;
  created_at: string;
  updated_at: string;
}

export interface ProofOrderDetail extends ProofOrderSummary {
  vendor_status: string | null;
  tracking_url: string | null;
  product_code: string | null;
  page_count: number;
  cover_url: string;
  shipping_address: ShippingAddress;
  last_polled_at: string | null;
  submitted_at: string | null;
  in_production_at: string | null;
  shipped_at: string | null;
  delivered_at: string | null;
  cancelled_at: string | null;
  failed_at: string | null;
  can_cancel: boolean;
  history: StatusEvent[];
}

export interface PrintExport {
  export_job_id: string;
  book_id: string;
  book_title: string;
  page_count: number | null;
  created_at: string;
}

export interface VendorInfo {
  configured: boolean;
  vendor: string | null;
  message: string | null;
}

export interface CreateProofOrderPayload {
  book_id: string;
  export_job_id: string;
  quantity: number;
  shipping_level: ShippingLevel;
  cover_url: string;
  shipping_address: ShippingAddress;
}
