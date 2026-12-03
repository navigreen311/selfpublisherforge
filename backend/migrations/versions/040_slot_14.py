"""Proof orders (P-11): ``proof_orders`` and ``proof_order_status_events``.

Fills migration slot 14 for package P-11 (roadmap P-23).

* ``proof_orders`` -- a physical proof copy ordered from a print vendor,
  printed from a completed PDF export. ``shipping_address`` is personal data.
  Quote amounts are NUMERIC(12,2).
* ``proof_order_status_events`` -- one row per status transition.

Revision ID: 040_slot_14
Revises: 039_slot_13
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "040_slot_14"
down_revision = "039_slot_13"
branch_labels = None
depends_on = None


def _base_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    ts = sa.DateTime(timezone=True)
    op.create_table(
        "proof_orders",
        *_base_columns(),
        sa.Column("book_id", sa.Uuid(), sa.ForeignKey("books.id", ondelete="CASCADE"), nullable=False),
        sa.Column("export_job_id", sa.Uuid(), sa.ForeignKey("export_jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("vendor", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="draft", nullable=False),
        sa.Column("quantity", sa.Integer(), server_default="1", nullable=False),
        sa.Column("shipping_level", sa.String(length=30), nullable=False),
        sa.Column("product_code", sa.String(length=64), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("interior_url", sa.String(length=1000), nullable=False),
        sa.Column("cover_url", sa.String(length=1000), nullable=False),
        sa.Column("shipping_address", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("quote_currency", sa.String(length=3), nullable=True),
        sa.Column("quote_subtotal", sa.Numeric(12, 2), nullable=True),
        sa.Column("quote_shipping", sa.Numeric(12, 2), nullable=True),
        sa.Column("quote_tax", sa.Numeric(12, 2), nullable=True),
        sa.Column("quote_total", sa.Numeric(12, 2), nullable=True),
        sa.Column("quoted_at", ts, nullable=True),
        sa.Column("vendor_order_id", sa.String(length=100), nullable=True),
        sa.Column("vendor_status", sa.String(length=60), nullable=True),
        sa.Column("tracking_url", sa.String(length=1000), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("last_polled_at", ts, nullable=True),
        sa.Column("submitted_at", ts, nullable=True),
        sa.Column("in_production_at", ts, nullable=True),
        sa.Column("shipped_at", ts, nullable=True),
        sa.Column("delivered_at", ts, nullable=True),
        sa.Column("cancelled_at", ts, nullable=True),
        sa.Column("failed_at", ts, nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('draft','submitted','in_production','shipped','delivered','cancelled','failed')",
            name="ck_proof_orders_status",
        ),
        sa.CheckConstraint("quantity BETWEEN 1 AND 10", name="ck_proof_orders_quantity"),
    )
    op.create_index("ix_proof_orders_org_id", "proof_orders", ["org_id"])
    op.create_index("ix_proof_orders_book_id", "proof_orders", ["book_id"])
    op.create_index("ix_proof_orders_export_job_id", "proof_orders", ["export_job_id"])
    op.create_index("ix_proof_orders_vendor_order_id", "proof_orders", ["vendor_order_id"])
    op.create_index("ix_proof_orders_status", "proof_orders", ["status"])
    op.create_index("ix_proof_orders_org_id_created_at", "proof_orders", ["org_id", "created_at"])

    op.create_table(
        "proof_order_status_events",
        *_base_columns(),
        sa.Column("proof_order_id", sa.Uuid(), sa.ForeignKey("proof_orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("from_status", sa.String(length=20), nullable=True),
        sa.Column("to_status", sa.String(length=20), nullable=False),
        sa.Column("occurred_at", ts, nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_proof_order_status_events_org_id", "proof_order_status_events", ["org_id"])
    op.create_index("ix_proof_order_status_events_proof_order_id", "proof_order_status_events", ["proof_order_id"])


def downgrade() -> None:
    op.drop_index("ix_proof_order_status_events_proof_order_id", table_name="proof_order_status_events")
    op.drop_index("ix_proof_order_status_events_org_id", table_name="proof_order_status_events")
    op.drop_table("proof_order_status_events")
    op.drop_index("ix_proof_orders_org_id_created_at", table_name="proof_orders")
    op.drop_index("ix_proof_orders_status", table_name="proof_orders")
    op.drop_index("ix_proof_orders_vendor_order_id", table_name="proof_orders")
    op.drop_index("ix_proof_orders_export_job_id", table_name="proof_orders")
    op.drop_index("ix_proof_orders_book_id", table_name="proof_orders")
    op.drop_index("ix_proof_orders_org_id", table_name="proof_orders")
    op.drop_table("proof_orders")
