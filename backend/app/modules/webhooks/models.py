"""SQLAlchemy models for outbound webhooks (P-06 / roadmap P-18).

Three tenant tables, all ``TenantModel`` so the tenant guard (D-6) filters
every read to the request's organization:

* ``webhook_endpoints`` -- a URL an organization registered, the event types
  it subscribes to, and its signing secret (encrypted at rest; see
  ``signing.py``). During a secret rotation the previous secret is kept until
  ``previous_secret_expires_at`` so receivers can switch over.
* ``webhook_deliveries`` -- one row per (endpoint, event): the attempt
  sequence for delivering that event to that endpoint. The unique constraint
  on ``(endpoint_id, event_id)`` is what makes fan-out idempotent: an event is
  queued for an endpoint at most once, however many sweeps see it.
* ``webhook_delivery_attempts`` -- one row per HTTP attempt: status code,
  latency, truncated response body, error. This is the log users inspect.

The org foreign keys cascade: deleting an organization deletes its endpoints
and their logs (unlike the platform audit log, these are not evidence).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import TenantModel

# Delivery states.
DELIVERY_PENDING = "pending"  # waiting for its next attempt
DELIVERY_SUCCEEDED = "succeeded"  # a 2xx was received
DELIVERY_FAILED = "failed"  # gave up after the maximum number of attempts
DELIVERY_CANCELLED = "cancelled"  # endpoint disabled/deactivated before delivery
DELIVERY_STATES = (DELIVERY_PENDING, DELIVERY_SUCCEEDED, DELIVERY_FAILED, DELIVERY_CANCELLED)


class WebhookEndpoint(TenantModel):
    __tablename__ = "webhook_endpoints"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    # Event-type patterns: exact ("book.created"), prefix ("book.*") or "*".
    event_types: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")

    # Fernet-encrypted signing secrets (never returned after creation/rotation).
    secret_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    previous_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    previous_secret_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    secret_rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)

    # Health.
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    disabled_reason: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    last_delivery_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    last_response_code: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)

    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )


class WebhookDelivery(TenantModel):
    __tablename__ = "webhook_deliveries"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    endpoint_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("webhook_endpoints.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # platform_events.id for real events; a fresh id for test events. No FK:
    # test events have no outbox row, and the log should outlive outbox pruning.
    event_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    # The exact envelope that is signed and sent on every attempt.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    is_test: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")

    status: Mapped[str] = mapped_column(String(20), nullable=False, default=DELIVERY_PENDING)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)

    __table_args__ = (
        UniqueConstraint("endpoint_id", "event_id", name="uq_webhook_deliveries_endpoint_event"),
        Index("ix_webhook_deliveries_due", "status", "next_attempt_at"),
    )


class WebhookDeliveryAttempt(TenantModel):
    __tablename__ = "webhook_delivery_attempts"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    delivery_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("webhook_deliveries.id", ondelete="CASCADE"), nullable=False, index=True
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    response_body: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    request_url: Mapped[str] = mapped_column(String(2048), nullable=False)

    __table_args__ = (UniqueConstraint("delivery_id", "attempt_number", name="uq_webhook_delivery_attempts_seq"),)


__all__ = [
    "DELIVERY_CANCELLED",
    "DELIVERY_FAILED",
    "DELIVERY_PENDING",
    "DELIVERY_STATES",
    "DELIVERY_SUCCEEDED",
    "WebhookDelivery",
    "WebhookDeliveryAttempt",
    "WebhookEndpoint",
]
