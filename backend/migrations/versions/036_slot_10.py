"""Reviews widget + review intelligence (P-07, slot 10).

* ``review_widgets`` -- the author's opt-in for the public embeddable widget
  (roadmap P-19). One per book per org; the public URL carries the random
  ``public_token``, never a row, book or org id.
* ``review_alert_rules`` -- author-configured alert rules read by the alert
  checker (the old ``POST /reviews/alerts`` returned ``{"id": "stub"}``).
* ``book_reviews`` gains the triage flags the review feed writes
  (``is_read``, ``is_flagged``, ``flag_notes``) and ``widget_published``, the
  per-review opt-in for the widget.
* The unique index on ``(source, source_review_id)`` becomes per org: global,
  an import by one org of a store review id another org already held failed
  with a conflict that leaked the other org's data. Downgrade restores the
  global index, which fails if two orgs now hold the same store review id.

Revision ID: 036_slot_10
Revises: 035_slot_09
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "036_slot_10"
down_revision = "035_slot_09"
branch_labels = None
depends_on = None


def _base_columns() -> list[sa.Column]:
    return [
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.add_column("book_reviews", sa.Column("is_read", sa.Boolean(), server_default=sa.text("false"), nullable=False))
    op.add_column(
        "book_reviews", sa.Column("is_flagged", sa.Boolean(), server_default=sa.text("false"), nullable=False)
    )
    op.add_column("book_reviews", sa.Column("flag_notes", sa.Text(), nullable=True))
    op.add_column(
        "book_reviews",
        sa.Column("widget_published", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )

    op.drop_index(
        "ix_book_reviews_source_id",
        table_name="book_reviews",
        postgresql_where=sa.text("source_review_id IS NOT NULL"),
    )
    op.create_index(
        "ix_book_reviews_org_source_id",
        "book_reviews",
        ["org_id", "source", "source_review_id"],
        unique=True,
        postgresql_where=sa.text("source_review_id IS NOT NULL"),
    )

    op.create_table(
        "review_widgets",
        sa.Column("book_id", sa.UUID(), nullable=False),
        sa.Column("public_token", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("max_reviews", sa.Integer(), server_default=sa.text("10"), nullable=False),
        sa.Column("show_reviewer_name", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        *_base_columns(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_review_widgets_book_id", "review_widgets", ["book_id"])
    op.create_index("ix_review_widgets_org_id", "review_widgets", ["org_id"])
    op.create_index("ix_review_widgets_public_token", "review_widgets", ["public_token"], unique=True)
    op.create_index("ix_review_widgets_org_book", "review_widgets", ["org_id", "book_id"], unique=True)

    op.create_table(
        "review_alert_rules",
        sa.Column("book_id", sa.UUID(), nullable=True),
        sa.Column("alert_type", sa.String(length=50), nullable=False),
        sa.Column("config", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("delivery_channels", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        *_base_columns(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_review_alert_rules_book_id", "review_alert_rules", ["book_id"])
    op.create_index("ix_review_alert_rules_org_id", "review_alert_rules", ["org_id"])
    op.create_index("ix_review_alert_rules_org_type", "review_alert_rules", ["org_id", "alert_type"])


def downgrade() -> None:
    op.drop_index("ix_review_alert_rules_org_type", table_name="review_alert_rules")
    op.drop_index("ix_review_alert_rules_org_id", table_name="review_alert_rules")
    op.drop_index("ix_review_alert_rules_book_id", table_name="review_alert_rules")
    op.drop_table("review_alert_rules")

    op.drop_index("ix_review_widgets_org_book", table_name="review_widgets")
    op.drop_index("ix_review_widgets_public_token", table_name="review_widgets")
    op.drop_index("ix_review_widgets_org_id", table_name="review_widgets")
    op.drop_index("ix_review_widgets_book_id", table_name="review_widgets")
    op.drop_table("review_widgets")

    op.drop_index(
        "ix_book_reviews_org_source_id",
        table_name="book_reviews",
        postgresql_where=sa.text("source_review_id IS NOT NULL"),
    )
    op.create_index(
        "ix_book_reviews_source_id",
        "book_reviews",
        ["source", "source_review_id"],
        unique=True,
        postgresql_where=sa.text("source_review_id IS NOT NULL"),
    )

    op.drop_column("book_reviews", "widget_published")
    op.drop_column("book_reviews", "flag_notes")
    op.drop_column("book_reviews", "is_flagged")
    op.drop_column("book_reviews", "is_read")
