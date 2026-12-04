/** Team management types — mirror backend app/modules/organization/schemas.py. */

/** The single role vocabulary (UserRole, decision D-3). */
export const TEAM_ROLES = ["owner", "admin", "editor", "writer", "viewer"] as const;
export type TeamRole = (typeof TEAM_ROLES)[number];

export type InvitationStatus = "pending" | "accepted" | "revoked" | "expired";

export interface TeamMember {
  id: string;
  user_id: string;
  email: string;
  name: string;
  role: TeamRole;
  joined_at: string;
}

export interface TeamMembersResponse {
  members: TeamMember[];
  total: number;
  current_user_id: string;
  current_role: TeamRole;
  can_manage: boolean;
}

export interface TeamInvitation {
  id: string;
  email: string;
  role: TeamRole;
  status: InvitationStatus;
  invited_at: string;
  expires_at: string;
  invited_by: string | null;
  last_sent_at: string | null;
  send_count: number;
  email_sent: boolean | null;
}

export interface TeamInvitationList {
  invitations: TeamInvitation[];
  total: number;
}

export interface InvitationPreview {
  org_name: string;
  email: string;
  role: TeamRole;
  expires_at: string;
  account_exists: boolean;
}

export interface InvitationAccepted {
  org_id: string;
  role: TeamRole;
  reauth_required: boolean;
}

export interface AcceptNewResult {
  user: { id: string; email: string; name: string; org_id: string; role: TeamRole };
  tokens: { access_token: string; refresh_token: string; token_type: string; expires_in: number };
}

/** Roles the current user may grant: only an owner grants owner. */
export function grantableRoles(currentRole: TeamRole): TeamRole[] {
  if (currentRole === "owner") return [...TEAM_ROLES];
  if (currentRole === "admin") return TEAM_ROLES.filter((r) => r !== "owner");
  return [];
}

/** Whether the current user may change/remove a member with this role. */
export function canActOn(currentRole: TeamRole, targetRole: TeamRole): boolean {
  if (currentRole === "owner") return true;
  if (currentRole === "admin") return targetRole !== "owner";
  return false;
}

/** The backend's error envelope message, or a fallback. */
export function apiErrorMessage(error: unknown, fallback: string): string {
  const data = (error as { response?: { data?: { error?: { message?: string } } } })?.response?.data;
  return data?.error?.message || fallback;
}

/** The backend's error code, if any. */
export function apiErrorCode(error: unknown): string | undefined {
  return (error as { response?: { data?: { error?: { code?: string } } } })?.response?.data?.error?.code;
}
