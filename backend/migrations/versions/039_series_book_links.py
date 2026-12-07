"""Series read-through: ordered book membership for specialty series (P-10).

Fills migration slot 13 (assigned to P-10 in PARALLEL_BUILD.md).

``series_book_links`` records which ``books`` row is volume 1, 2, 3 ... of an
existing ``book_series`` row. ``book_series`` stays the series of record (name,
type, branding); it has no link to ``books`` -- the table sales and royalty
rows are attributed to -- and no stored volume order, and changing it belongs
to the specialty package. See app/modules/series_analytics/models.py.

Revision ID: 039_slot_13
Revises: 038_slot_12
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "039_slot_13"
down_revision = "038_slot_12"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "series_book_links",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("book_series_id", sa.Uuid(), nullable=False),
        sa.Column("book_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["book_series_id"], ["book_series.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("book_series_id", "position", name="uq_series_book_links_series_position"),
        sa.UniqueConstraint("book_series_id", "book_id", name="uq_series_book_links_series_book"),
    )
    op.create_index("ix_series_book_links_org_id", "series_book_links", ["org_id"])
    op.create_index("ix_series_book_links_book_series_id", "series_book_links", ["book_series_id"])


def downgrade() -> None:
    op.drop_index("ix_series_book_links_book_series_id", table_name="series_book_links")
    op.drop_index("ix_series_book_links_org_id", table_name="series_book_links")
    op.drop_table("series_book_links")
