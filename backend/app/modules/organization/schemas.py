"""Pydantic request/response schemas for the organization and team modules.

Roles are the single ``UserRole`` vocabulary (decision D-3):
owner / admin / editor / writer / viewer. The old admin/member/viewer set is
gone -- no token ever carried "member".
"""

import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.schemas.common import PlanTier

RoleName = Literal["owner", "admin", "editor", "writer", "viewer"]
InvitationStatus = Literal["pending", "accepted", "revoked", "expired"]

# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


class OrganizationUpdateRequest(BaseModel):
    """Request to update organization details."""

    name: str | None = Field(None, min_length=1, max_length=255)
    description: str | None = None


class InvitationCreateRequest(BaseModel):
    """Request to invite someone to the organization."""

    email: EmailStr
    # Least privilege by default.
    role: RoleName = "viewer"


class RoleChangeRequest(BaseModel):
    """Request to change a member's role."""

    role: RoleName


class InvitationTokenRequest(BaseModel):
    """A raw invitation token, sent in the body so it stays out of URLs and logs."""

    token: str = Field(..., min_length=16, max_length=256)


class InvitationAcceptNewRequest(InvitationTokenRequest):
    """Accept an invitation by creating a new account."""

    name: str = Field(..., min_length=1, max_length=255)
    password: str = Field(..., min_length=8, max_length=128)

    @field_validator("password")
    @classmethod
    def validate_password_strength(cls, v: str) -> str:
        # Same rules as auth's RegisterRequest, so an invited account is held
        # to the same bar as a self-registered one.
        if not re.search(r"[A-Z]", v):
            raise ValueError("Password must contain at least one uppercase letter")
        if not re.search(r"[a-z]", v):
            raise ValueError("Password must contain at least one lowercase letter")
        if not re.search(r"\d", v):
            raise ValueError("Password must contain at least one digit")
        if not re.search(r"[!@#$%^&*()_+\-=\[\]{};':\"\\|,.<>\/?`~]", v):
            raise ValueError("Password must contain at least one special character")
        return v


# ---------------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------------


class OrganizationResponse(BaseModel):
    """Organization details."""

    id: UUID
    name: str
    description: str | None
    tier: PlanTier
    created_at: datetime
    updated_at: datetime


class MemberResponse(BaseModel):
    """Organization member details."""

    id: UUID
    user_id: UUID
    email: str
    name: str
    role: RoleName
    joined_at: datetime


class MemberListResponse(BaseModel):
    """Response containing list of organization members."""

    members: list[MemberResponse]
    total: int


class TeamMembersResponse(MemberListResponse):
    """Members plus who is asking, so the UI knows which controls to show."""

    current_user_id: UUID
    current_role: RoleName
    can_manage: bool


class InvitationResponse(BaseModel):
    """Organization invitation details. Never carries the token."""

    id: UUID
    email: str
    role: RoleName
    status: InvitationStatus
    invited_at: datetime
    expires_at: datetime
    invited_by: UUID | None = None
    last_sent_at: datetime | None = None
    send_count: int = 0
    email_sent: bool | None = None


class InvitationListResponse(BaseModel):
    """Response containing list of invitations."""

    invitations: list[InvitationResponse]
    total: int


class InvitationPreviewResponse(BaseModel):
    """What the bearer of a valid token may see before accepting."""

    org_name: str
    email: str
    role: RoleName
    expires_at: datetime
    account_exists: bool


class InvitationAcceptedResponse(BaseModel):
    """Result of an existing user accepting an invitation.

    The user's sessions are revoked when they change organization (every
    token names the old org), so the client must sign in again.
    """

    org_id: UUID
    role: RoleName
    reauth_required: bool = True


class MemberRemovedResponse(BaseModel):
    """Result of removing a member."""

    user_id: UUID
    sessions_revoked: int
    api_keys_revoked: int
    message: str
