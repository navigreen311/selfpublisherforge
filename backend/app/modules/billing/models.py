"""SQLAlchemy models for billing events and audit trail."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base, TenantModel, TenantScoped


class BillingEvent(TenantScoped, Base):
    """Billing event record for audit trail and idempotency.

    Tracks all billing-related events from Stripe webhooks including
    subscription changes, payment failures, and cancellations.
    Used for idempotency (preventing duplicate processing) and
    triggering win-back campaigns.
    """

    __tablename__ = "billing_events"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        comment="Type of event: subscription_upgraded, payment_failed, etc.",
    )
    stripe_event_id: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        unique=True,
        index=True,
        comment="Stripe event ID for idempotency",
    )
    event_data: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        comment="Event payload data",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    __table_args__ = (
        Index("ix_billing_events_org_created", "org_id", created_at.desc()),
        Index("ix_billing_events_type", "event_type"),
        Index(
            "ix_billing_events_org_type",
            "org_id",
            "event_type",
            created_at.desc(),
        ),
        UniqueConstraint("stripe_event_id", name="uq_billing_events_stripe_id"),
    )


class Invoice(TenantScoped, Base):
    """A billing invoice row.

    Created by migration 018 and never declared in the model layer; the admin
    billing view is still a stub (T-010b) and reads nothing from it.
    """

    __tablename__ = "invoices"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    currency: Mapped[str | None] = mapped_column(String(10), nullable=True, default="USD")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    status: Mapped[str | None] = mapped_column(String(50), nullable=True, default="paid")
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True, default=None)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True, default=None)
    pdf_url: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=True
    )


class Webhook(TenantScoped, Base):
    """An outbound webhook subscription.

    Created by migration 018. `settings/router.py` exposes /webhooks endpoints
    that do not read this table.
    """

    __tablename__ = "webhooks"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    events: Mapped[list] = mapped_column(ARRAY(Text()), nullable=False)
    secret: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    status: Mapped[str | None] = mapped_column(String(50), nullable=True, default="active")
    last_delivery_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    last_response_code: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=True
    )


# ---------------------------------------------------------------------------
# Feature flags (P-19, migration 044). They live here rather than in
# admin/models.py because this module is in the model barrel
# (app/models/__init__.py), which `alembic check` and the test schema read;
# flags are entitlements, next to the billing tables. The admin panel manages
# them; ``app.modules.billing.feature_flags`` is the read helper.
# ---------------------------------------------------------------------------


class FeatureFlag(Base):
    """A platform feature flag: a key with a global default.

    Platform-wide (no org): managed only by platform administrators.
    ``FeatureFlagOverride`` rows turn a flag on or off for one organization.
    """

    __tablename__ = "feature_flags"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    key: Mapped[str] = mapped_column(String(100), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    description: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (UniqueConstraint("key", name="uq_feature_flags_key"),)


class FeatureFlagOverride(TenantModel):
    """One organization's override of a flag's global default.

    A tenant table (D-6): reads in an org's request are filtered to that org.
    Platform-admin views that list every org's overrides use ``tenant_bypass``.
    """

    __tablename__ = "feature_flag_overrides"

    flag_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("feature_flags.id", ondelete="CASCADE"), nullable=False, index=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, default=None)

    __table_args__ = (UniqueConstraint("flag_id", "org_id", name="uq_feature_flag_overrides_flag_org"),)
