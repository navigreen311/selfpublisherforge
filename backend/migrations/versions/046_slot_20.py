"""competitor_books: an ASIN is unique per organisation, not globally (P-24).

Fills migration slot 20.

``competitor_books.asin`` was UNIQUE across the whole table (migration 001,
constraint ``competitor_books_asin_key``), so once one organisation tracked a
book no other organisation could get a row for it: competitor_finder answered
409 ``ASIN_NOT_TRACKABLE`` as a workaround (P-18, escalation E-1).

* ``uq_competitor_books_org_asin`` -- UNIQUE (org_id, asin): each organisation
  tracks a book at most once.
* ``uq_competitor_books_asin_no_org`` -- UNIQUE (asin) WHERE org_id IS NULL:
  rows with no organisation (the shared market catalogue) keep the old
  one-row-per-ASIN rule. A plain (org_id, asin) constraint would not give
  that, because Postgres treats NULLs as distinct.

Downgrade restores the global constraint; it fails if two organisations now
track the same ASIN (remove the duplicates first) -- the data it would have
to drop is real.

Revision ID: 046_slot_20
Revises: 045_slot_19
Create Date: 2026-12-07
"""

import sqlalchemy as sa
from alembic import op

revision = "046_slot_20"
down_revision = "045_slot_19"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("competitor_books_asin_key", "competitor_books", type_="unique")
    op.create_unique_constraint("uq_competitor_books_org_asin", "competitor_books", ["org_id", "asin"])
    op.create_index(
        "uq_competitor_books_asin_no_org",
        "competitor_books",
        ["asin"],
        unique=True,
        postgresql_where=sa.text("org_id IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_competitor_books_asin_no_org", table_name="competitor_books")
    op.drop_constraint("uq_competitor_books_org_asin", "competitor_books", type_="unique")
    op.create_unique_constraint("competitor_books_asin_key", "competitor_books", ["asin"])
