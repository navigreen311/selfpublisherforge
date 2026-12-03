"""Tax expenses (P-05, roadmap P-22).

Fills migration slot 08 for P-05: the ``tax_expenses`` table behind
``/api/v1/tax/expenses``. Tenant-scoped (``org_id``, cascade on org delete);
``book_id`` and ``created_by`` are set NULL when the book or user goes.

Revision ID: 034_slot_08
Revises: 033_slot_07
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "034_slot_08"
down_revision = "033_slot_07"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tax_expenses",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("category", sa.String(length=50), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("vendor", sa.String(length=200), nullable=True),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), server_default="USD", nullable=False),
        sa.Column("expense_date", sa.Date(), nullable=False),
        sa.Column("tax_year", sa.Integer(), nullable=False),
        sa.Column("book_id", sa.Uuid(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("amount > 0", name="ck_tax_expenses_amount_positive"),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_tax_expenses_org_id", "tax_expenses", ["org_id"])
    op.create_index("ix_tax_expenses_org_year", "tax_expenses", ["org_id", "tax_year"])
    op.create_index("ix_tax_expenses_org_date", "tax_expenses", ["org_id", "expense_date"])


def downgrade() -> None:
    op.drop_index("ix_tax_expenses_org_date", table_name="tax_expenses")
    op.drop_index("ix_tax_expenses_org_year", table_name="tax_expenses")
    op.drop_index("ix_tax_expenses_org_id", table_name="tax_expenses")
    op.drop_table("tax_expenses")
