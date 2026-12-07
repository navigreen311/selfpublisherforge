export interface PlatformStats {
  total_users: number;
  active_users: number;
  total_organizations: number;
  active_organizations: number;
  mrr: number;
  active_subscriptions: number;
  total_api_calls_today: number;
  total_storage_gb: number;
}

export interface AdminUser {
  id: string;
  email: string;
  name: string;
  role: "user" | "admin" | "superadmin";
  org_id: string;
  org_name: string;
  is_active: boolean;
  is_banned: boolean;
  created_at: string;
  last_login_at: string | null;
}

export interface AdminOrganization {
  id: string;
  name: string;
  slug: string;
  plan_tier: "free" | "pro" | "enterprise";
  member_count: number;
  created_at: string;
  subscription_status: "active" | "cancelled" | "past_due" | null;
  mrr: number;
}

export interface AuditLogEntry {
  id: string;
  user_id: string;
  user_email: string;
  action: string;
  resource_type: string;
  resource_id: string | null;
  details: Record<string, unknown> | null;
  ip_address: string | null;
  created_at: string;
}

export interface UserFilters {
  search?: string;
  role?: string;
  is_active?: boolean;
  is_banned?: boolean;
}

export interface OrgFilters {
  search?: string;
  plan_tier?: string;
  subscription_status?: string;
}

export interface AuditLogFilters {
  user_id?: string;
  /** Exact action, or a prefix ending in "." (e.g. "auth."). */
  action?: string;
  resource_type?: string;
  org_id?: string;
  start_date?: string;
  end_date?: string;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export interface PlatformStatsDetailed {
  users_total: number;
  users_active_week: number;
  organizations: number;
  books: number;
  ai_tasks_month: number;
  tokens_month: number;
  storage_used_bytes: number;
  monthly_revenue: number;
}

export interface ActivityLogEntry {
  id: string;
  user_id?: string | null;
  user_name: string;
  user_email: string;
  org_id?: string | null;
  action: string;
  resource_type?: string | null;
  resource_id?: string | null;
  details?: Record<string, unknown> | null;
  ip_address?: string | null;
  created_at: string;
}

export interface AdminUserDetail {
  id: string;
  email: string;
  name: string;
  role: string;
  status: string;
  org_id: string;
  org_name: string;
  last_active?: string;
  books_count: number;
  manuscripts_count: number;
  ai_tasks_count: number;
  permissions: string[];
}

export interface InviteUserPayload {
  email: string;
  role: string;
  message?: string;
  /** Organization to invite into (default: the admin's own). */
  org_id?: string;
}

export interface UpdateUserPayload {
  role?: string;
  status?: string;
  permissions?: string[];
}

export interface AdminOrgDetail {
  id: string;
  name: string;
  slug: string;
  plan_tier: string;
  subscription_status?: string | null;
  owner_name: string;
  member_count: number;
  books_count: number;
  projects_count?: number;
  storage_used_bytes: number;
  storage_limit_bytes: number;
  feature_toggles: Record<string, boolean>;
  created_at: string;
}

export interface UpdateOrgPayload {
  name?: string;
  /** flag key -> override (null clears the override) */
  feature_toggles?: Record<string, boolean | null>;
}

export interface UsageMeterData {
  used: number;
  /** null = unlimited (or not limited by the plan) */
  limit: number | null;
  percentage: number | null;
  /** How the figure is counted (shown next to it). */
  basis: string;
}

export interface BillingInvoice {
  id: string;
  /** Dollars (the invoices table stores Numeric(10,2)). */
  amount: number;
  currency: string | null;
  description: string | null;
  status: string | null;
  period_start: string | null;
  period_end: string | null;
  pdf_url: string | null;
  created_at: string | null;
}

export interface BillingOverviewData {
  org_id: string | null;
  plan_tier: string;
  plan_name: string;
  /** Dollars per month, list price. */
  plan_price: number;
  subscription_status: string | null;
  stripe_subscription_id: string | null;
  has_stripe_customer: boolean;
  cancel_at_period_end: boolean;
  current_period_start: string | null;
  next_billing: string | null;
  usage: {
    projects: UsageMeterData;
    ai_generations_today: UsageMeterData;
    ai_tokens_month: UsageMeterData;
  };
  invoices: BillingInvoice[];
}

export interface FeatureFlag {
  key: string;
  /** Alias of key returned by the API. */
  flag_key?: string;
  enabled: boolean;
  description: string | null;
  /** org id -> override value */
  overrides: Record<string, boolean>;
  /** false for a code-known flag no admin has written yet (shown with its default). */
  persisted: boolean;
}

export interface FeatureFlagsResponse {
  flags: FeatureFlag[];
}

export interface ActivityLogResponse {
  activities: ActivityLogEntry[];
  total: number;
}
