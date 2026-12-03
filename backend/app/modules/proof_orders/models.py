"""SQLAlchemy models for the proof_orders module (P-11 / roadmap P-23).

``proof_orders`` -- one physical proof copy order for a book, printed from a
completed print-ready PDF export by the vendor named in ``vendor``.
``proof_order_status_events`` -- the order's status history: one row per
transition, timestamped, with where it came from (user, vendor poll, system).

The shipping address is personal data. It lives only in
``proof_orders.shipping_address``; it is never copied into status events,
platform events, audit metadata or logs.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import TenantModel


class ProofOrder(TenantModel):
    __tablename__ = "proof_orders"

    book_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True)
    export_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("export_jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(nullable=True)

    vendor: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft", server_default="draft")

    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    shipping_level: Mapped[str] = mapped_column(String(30), nullable=False)
    product_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False)
    interior_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    cover_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    shipping_address: Mapped[dict] = mapped_column(JSONB, nullable=False)  # PII

    # Quote shown to the user before submit (money: Decimal, never float).
    quote_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    quote_subtotal: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    quote_shipping: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    quote_tax: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    quote_total: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    quoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # What the vendor knows the order as, and the last raw status it reported.
    vendor_order_id: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    vendor_status: Mapped[str | None] = mapped_column(String(60), nullable=True)
    tracking_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # One timestamp per state entered.
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    in_production_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    events: Mapped[list[ProofOrderStatusEvent]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="ProofOrderStatusEvent.occurred_at",
        lazy="selectin",
    )

    __table_args__ = (
        Index("ix_proof_orders_org_id_created_at", "org_id", "created_at"),
        Index("ix_proof_orders_status", "status"),
        CheckConstraint(
            "status IN ('draft','submitted','in_production','shipped','delivered','cancelled','failed')",
            name="ck_proof_orders_status",
        ),
        CheckConstraint("quantity BETWEEN 1 AND 10", name="ck_proof_orders_quantity"),
    )


class ProofOrderStatusEvent(TenantModel):
    __tablename__ = "proof_order_status_events"

    proof_order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("proof_orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str] = mapped_column(String(20), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)  # user | vendor | system
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)

    order: Mapped[ProofOrder] = relationship(back_populates="events")
