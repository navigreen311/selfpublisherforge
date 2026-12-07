"""SQLAlchemy models for the team module (P-04 / roadmap P-21).

``TeamInvitation`` is the real invitation record behind
``POST /team/invitations`` and ``POST /orgs/{org_id}/invitations``.

Why a new table rather than the legacy ``invitations`` one: that table
(``app.models.organization.Invitation``, created by migration 023) has no
token column, so an invitation could never be accepted, and it is a plain
``BaseModel`` the tenant guard does not cover. ``UserService.invite_member``
(users/**, owned by P-01) still writes to it; retiring it is a follow-up for
that module's owner.

The raw invitation token is never stored: only its SHA-256 (``token_hash``),
the same scheme the auth module uses for email-verification and reset tokens.
The token is 32 random bytes, so a fast hash is enough -- there is nothing to
brute-force.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import TenantModel

# Single role vocabulary (D-3): the values of app.models.user.UserRole.
INVITATION_ROLES = ("owner", "admin", "editor", "writer", "viewer")
INVITATION_STATUSES = ("pending", "accepted", "revoked", "expired")


class TeamInvitation(TenantModel):
    """An invitation for an email address to join an organization with a role."""

    __tablename__ = "team_invitations"

    # TenantModel declares org_id without a foreign key; an invitation is
    # meaningless without its org, so this one cascades.
    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Stored lower-cased; compared lower-cased.
    email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", server_default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    invited_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )
    accepted_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    send_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    __table_args__ = (
        CheckConstraint(
            "role IN ('owner', 'admin', 'editor', 'writer', 'viewer')",
            name="ck_team_invitations_role",
        ),
        CheckConstraint(
            "status IN ('pending', 'accepted', 'revoked', 'expired')",
            name="ck_team_invitations_status",
        ),
        # At most one pending invitation per address per org.
        Index(
            "uq_team_invitations_org_email_pending",
            "org_id",
            "email",
            unique=True,
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
        Index("ix_team_invitations_org_status", "org_id", "status"),
    )
