"""SQLAlchemy models for the privacy module (P-12).

One table, ``privacy_requests``: a user's data-export and erasure requests and
where each one stands. It is a ``TenantModel`` so the tenant guard (D-6)
scopes every read to the caller's organization; the routes additionally
filter by ``user_id`` -- a request belongs to one person, not to the org.

Lifecycles
----------
export:  pending -> processing -> ready -> expired
                               \\-> failed
erasure: scheduled -> processing -> completed
                   \\-> cancelled     \\-> blocked (last owner, re-checked at run time)
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import TenantModel

KIND_EXPORT = "export"
KIND_ERASURE = "erasure"

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_READY = "ready"
STATUS_FAILED = "failed"
STATUS_EXPIRED = "expired"
STATUS_SCHEDULED = "scheduled"
STATUS_CANCELLED = "cancelled"
STATUS_COMPLETED = "completed"
STATUS_BLOCKED = "blocked"


class PrivacyRequest(TenantModel):
    __tablename__ = "privacy_requests"

    # The user row survives erasure as a tombstone, so this FK never dangles
    # because of an erasure; CASCADE only matters if an org is hard-deleted.
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    # erasure: when the grace period ends and the erase task may run.
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    # export: when the bundle stops being downloadable.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True, default=None)
    file_size: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    # A short, user-safe reason code/message. Never a stack trace.
    error: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)

    __table_args__ = (
        Index("ix_privacy_requests_user_kind_status", "user_id", "kind", "status"),
        CheckConstraint("kind IN ('export', 'erasure')", name="ck_privacy_requests_kind"),
    )


__all__ = [
    "KIND_ERASURE",
    "KIND_EXPORT",
    "STATUS_BLOCKED",
    "STATUS_CANCELLED",
    "STATUS_COMPLETED",
    "STATUS_EXPIRED",
    "STATUS_FAILED",
    "STATUS_PENDING",
    "STATUS_PROCESSING",
    "STATUS_READY",
    "STATUS_SCHEDULED",
    "PrivacyRequest",
]
