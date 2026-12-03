"use client";

import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type {
  PlatformStats,
  AdminUser,
  AdminOrganization,
  AuditLogEntry,
  UserFilters,
  OrgFilters,
  AuditLogFilters,
  PaginatedResponse,
  PlatformStatsDetailed,
  ActivityLogEntry,
  AdminUserDetail,
  InviteUserPayload,
  UpdateUserPayload,
  AdminOrgDetail,
  UpdateOrgPayload,
  BillingOverviewData,
  ActivityLogResponse,
  FeatureFlag,
  FeatureFlagsResponse,
} from "./types";

export type * from "./types";

// ─── Query Keys ──────────────────────────────────────────────────────────────

export const adminKeys = {
  all: ["admin"] as const,
  stats: ["admin", "stats"] as const,
  users: (filters: UserFilters, page: number) => ["admin", "users", filters, page] as const,
  orgs: (filters: OrgFilters, page: number) => ["admin", "orgs", filters, page] as const,
  auditLog: (filters: AuditLogFilters, page: number) => ["admin", "audit-log", filters, page] as const,
  featureFlags: ["admin", "feature-flags"] as const,
};

// ─── Platform Stats Hooks ────────────────────────────────────────────────────

export function usePlatformStats() {
  return useQuery({
    queryKey: adminKeys.stats,
    queryFn: async () => {
      const { data } = await api.get<PlatformStats>("/api/v1/admin/stats");
      return data;
    },
  });
}

// ─── User Management Hooks ───────────────────────────────────────────────────

export function useAdminUsers(filters: UserFilters = {}, page = 1, pageSize = 20) {
  return useQuery({
    queryKey: adminKeys.users(filters, page),
    queryFn: async () => {
      const params = new URLSearchParams();
      if (filters.search) params.append("search", filters.search);
      if (filters.role) params.append("role", filters.role);
      if (filters.is_active !== undefined) params.append("is_active", String(filters.is_active));
      if (filters.is_banned !== undefined) params.append("is_banned", String(filters.is_banned));
      params.append("page", String(page));
      params.append("page_size", String(pageSize));

      const { data } = await api.get<PaginatedResponse<AdminUser>>(
        `/api/v1/admin/users?${params.toString()}`
      );
      return data;
    },
  });
}

export function useUpdateUser() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({
      userId,
      updates,
    }: {
      userId: string;
      updates: { role?: string; is_banned?: boolean };
    }) => {
      const { data } = await api.patch<AdminUser>(
        `/api/v1/admin/users/${userId}`,
        updates
      );
      return data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin", "users"] });
      qc.invalidateQueries({ queryKey: adminKeys.stats });
    },
  });
}

// ─── Organization Management Hooks ───────────────────────────────────────────

export function useAdminOrgs(filters: OrgFilters = {}, page = 1, pageSize = 20) {
  return useQuery({
    queryKey: adminKeys.orgs(filters, page),
    queryFn: async () => {
      const params = new URLSearchParams();
      if (filters.search) params.append("search", filters.search);
      if (filters.plan_tier) params.append("plan_tier", filters.plan_tier);
      if (filters.subscription_status) params.append("subscription_status", filters.subscription_status);
      params.append("page", String(page));
      params.append("page_size", String(pageSize));

      const { data } = await api.get<PaginatedResponse<AdminOrganization>>(
        `/api/v1/admin/organizations?${params.toString()}`
      );
      return data;
    },
  });
}

// ─── Audit Log Hooks ─────────────────────────────────────────────────────────

/**
 * The platform audit log, read from GET /api/v1/admin/activity (the backend
 * has no /admin/audit-log route). Pages are mapped onto the paginated shape
 * the AuditLog component renders.
 */
export function useAuditLog(filters: AuditLogFilters = {}, page = 1, pageSize = 50) {
  return useQuery({
    queryKey: adminKeys.auditLog(filters, page),
    queryFn: async (): Promise<PaginatedResponse<AuditLogEntry>> => {
      const params: Record<string, string | number> = {
        limit: pageSize,
        offset: (page - 1) * pageSize,
      };
      if (filters.action) params.action = filters.action;
      if (filters.resource_type) params.resource_type = filters.resource_type;
      if (filters.org_id) params.org_id = filters.org_id;
      if (filters.user_id) params.actor_user_id = filters.user_id;
      if (filters.start_date) params.from_date = filters.start_date;
      if (filters.end_date) params.to_date = filters.end_date;

      const { data } = await api.get<ActivityLogResponse>("/api/v1/admin/activity", { params });
      return {
        items: data.activities.map((a) => ({
          id: a.id,
          user_id: a.user_id ?? "",
          user_email: a.user_email || a.user_name,
          action: a.action,
          resource_type: a.resource_type ?? "",
          resource_id: a.resource_id ?? null,
          details: a.details ?? null,
          ip_address: a.ip_address ?? null,
          created_at: a.created_at,
        })),
        total: data.total,
        page,
        page_size: pageSize,
        total_pages: Math.max(1, Math.ceil(data.total / pageSize)),
      };
    },
  });
}

// ─── Feature Flag Hooks ──────────────────────────────────────────────────────

export function useFeatureFlags() {
  return useQuery({
    queryKey: adminKeys.featureFlags,
    queryFn: async () => {
      const { data } = await api.get<FeatureFlagsResponse>("/api/v1/admin/feature-flags");
      return data.flags;
    },
  });
}

function useFlagMutation<TVars>(fn: (vars: TVars) => Promise<FeatureFlag | void>) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: adminKeys.featureFlags });
    },
  });
}

export function useCreateFeatureFlag() {
  return useFlagMutation(async (vars: { key: string; enabled: boolean; description?: string }) => {
    const { data } = await api.post<FeatureFlag>("/api/v1/admin/feature-flags", vars);
    return data;
  });
}

export function useUpdateFeatureFlag() {
  return useFlagMutation(async ({ key, ...body }: { key: string; enabled: boolean; description?: string }) => {
    const { data } = await api.put<FeatureFlag>(`/api/v1/admin/feature-flags/${encodeURIComponent(key)}`, body);
    return data;
  });
}

export function useDeleteFeatureFlag() {
  return useFlagMutation(async (key: string) => {
    await api.delete(`/api/v1/admin/feature-flags/${encodeURIComponent(key)}`);
  });
}

export function useSetFlagOverride() {
  return useFlagMutation(async ({ key, orgId, enabled }: { key: string; orgId: string; enabled: boolean }) => {
    const { data } = await api.put<FeatureFlag>(
      `/api/v1/admin/feature-flags/${encodeURIComponent(key)}/orgs/${orgId}`,
      { enabled }
    );
    return data;
  });
}

export function useClearFlagOverride() {
  return useFlagMutation(async ({ key, orgId }: { key: string; orgId: string }) => {
    const { data } = await api.delete<FeatureFlag>(
      `/api/v1/admin/feature-flags/${encodeURIComponent(key)}/orgs/${orgId}`
    );
    return data;
  });
}

export function useDetailedPlatformStats() {
  return useQuery({
    queryKey: [...adminKeys.all, "detailed-stats"],
    queryFn: async () => {
      const res = await api.get("/api/v1/admin/stats");
      return res.data as PlatformStatsDetailed;
    },
    retry: (failureCount, error: any) => {
      // Don't retry on auth/permission errors — they won't resolve on retry
      const status = error?.response?.status;
      if (status === 401 || status === 403 || status === 404) return false;
      return failureCount < 2;
    },
  });
}

export function useActivityLog(filters?: { action?: string; resource_type?: string; limit?: number }) {
  return useQuery({
    queryKey: [...adminKeys.all, "activity", filters],
    queryFn: async () => {
      const res = await api.get("/api/v1/admin/activity", { params: filters });
      return res.data as { activities: ActivityLogEntry[]; total: number };
    },
  });
}

export function useAdminUserDetail(userId: string | undefined) {
  return useQuery({
    queryKey: [...adminKeys.all, "user", userId],
    queryFn: async () => {
      const res = await api.get(`/api/v1/admin/users/${userId}`);
      return res.data as AdminUserDetail;
    },
    enabled: !!userId,
  });
}

export function useInviteUser() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (data: InviteUserPayload) => {
      const res = await api.post("/api/v1/admin/users/invite", data);
      return res.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: adminKeys.all });
    },
  });
}

export function useUpdateAdminUser() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ userId, data }: { userId: string; data: UpdateUserPayload }) => {
      const res = await api.patch(`/api/v1/admin/users/${userId}`, data);
      return res.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: adminKeys.all });
    },
  });
}

export function useDeactivateUser() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (userId: string) => {
      const res = await api.post(`/api/v1/admin/users/${userId}/deactivate`);
      return res.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: adminKeys.all });
    },
  });
}

export function useResetUserPassword() {
  return useMutation({
    mutationFn: async (userId: string) => {
      const res = await api.post(`/api/v1/admin/users/${userId}/reset-password`);
      return res.data;
    },
  });
}

export function useAdminOrganizations() {
  return useQuery({
    queryKey: [...adminKeys.all, "organizations-list"],
    queryFn: async () => {
      const res = await api.get("/api/v1/admin/organizations");
      return res.data as AdminOrgDetail[];
    },
  });
}

export function useAdminOrgDetail(orgId: string | undefined) {
  return useQuery({
    queryKey: [...adminKeys.all, "org", orgId],
    queryFn: async () => {
      const res = await api.get(`/api/v1/admin/organizations/${orgId}`);
      return res.data as AdminOrgDetail;
    },
    enabled: !!orgId,
  });
}

export function useUpdateAdminOrg() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ orgId, data }: { orgId: string; data: UpdateOrgPayload }) => {
      const res = await api.patch(`/api/v1/admin/organizations/${orgId}`, data);
      return res.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: adminKeys.all });
    },
  });
}

/** An organization's plan, subscription and usage (default: the admin's own org). */
export function useAdminBilling(orgId?: string) {
  return useQuery({
    queryKey: [...adminKeys.all, "billing", orgId ?? "own"],
    queryFn: async () => {
      const res = await api.get("/api/v1/admin/billing", { params: orgId ? { org_id: orgId } : undefined });
      return res.data as BillingOverviewData;
    },
  });
}

export function useAdminBillingUsage(orgId?: string) {
  return useQuery({
    queryKey: [...adminKeys.all, "billing-usage", orgId ?? "own"],
    queryFn: async () => {
      const res = await api.get("/api/v1/admin/billing/usage", { params: orgId ? { org_id: orgId } : undefined });
      return res.data;
    },
  });
}
