"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type {
  AcceptNewResult,
  InvitationAccepted,
  InvitationPreview,
  TeamInvitation,
  TeamInvitationList,
  TeamMember,
  TeamMembersResponse,
  TeamRole,
} from "./types";

export type * from "./types";

const BASE = "/api/v1/team";

export const teamKeys = {
  members: ["team", "members"] as const,
  invitations: ["team", "invitations"] as const,
};

export function useTeamMembers() {
  return useQuery({
    queryKey: teamKeys.members,
    queryFn: async () => (await api.get<TeamMembersResponse>(`${BASE}/members`)).data,
  });
}

export function useTeamInvitations(enabled: boolean) {
  return useQuery({
    queryKey: teamKeys.invitations,
    queryFn: async () => (await api.get<TeamInvitationList>(`${BASE}/invitations`)).data,
    enabled,
  });
}

export function useInviteMember() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: { email: string; role: TeamRole }) =>
      (await api.post<TeamInvitation>(`${BASE}/invitations`, body)).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: teamKeys.invitations }),
  });
}

export function useResendInvitation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (id: string) =>
      (await api.post<TeamInvitation>(`${BASE}/invitations/${id}/resend`)).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: teamKeys.invitations }),
  });
}

export function useRevokeInvitation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (id: string) =>
      (await api.delete<TeamInvitation>(`${BASE}/invitations/${id}`)).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: teamKeys.invitations }),
  });
}

export function useChangeMemberRole() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ userId, role }: { userId: string; role: TeamRole }) =>
      (await api.patch<TeamMember>(`${BASE}/members/${userId}`, { role })).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: teamKeys.members }),
  });
}

export function useRemoveMember() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (userId: string) => (await api.delete(`${BASE}/members/${userId}`)).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: teamKeys.members }),
  });
}

// ─── Invitee side (token in the request body, never in a URL) ───────────────

export async function previewInvitation(token: string): Promise<InvitationPreview> {
  return (await api.post<InvitationPreview>(`${BASE}/invitations/preview`, { token })).data;
}

export async function acceptInvitation(token: string): Promise<InvitationAccepted> {
  return (await api.post<InvitationAccepted>(`${BASE}/invitations/accept`, { token })).data;
}

export async function acceptInvitationNew(body: {
  token: string;
  name: string;
  password: string;
}): Promise<AcceptNewResult> {
  return (await api.post<AcceptNewResult>(`${BASE}/invitations/accept-new`, body)).data;
}
