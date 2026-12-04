"""Knowledge vault: Postgres full-text fallback index + durable index outbox (P-15).

Fills migration slot 17 (platform sprint, T-036).

* ``ix_knowledge_entries_fts`` -- GIN index on a weighted tsvector of
  ``title`` (A) and ``content`` (B). It is an expression index rather than a
  stored tsvector column, so the model and ``alembic check`` stay unchanged
  (autogenerate does not compare expression indexes). The expression must
  match ``FTS_DOCUMENT_SQL`` in app/modules/knowledge_vault/db_search.py, or
  the fallback search cannot use the index.
* ``knowledge_index_outbox`` -- search-index work deferred while Elasticsearch
  was down (replaces the in-memory retry set, which a restart emptied).

Revision ID: 043_slot_17
Revises: 042_slot_16
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "043_slot_17"
down_revision = "042_slot_16"
branch_labels = None
depends_on = None


_FTS_EXPRESSION = (
    "(setweight(to_tsvector('english'::regconfig, coalesce(title, '')), 'A') || "
    "setweight(to_tsvector('english'::regconfig, coalesce(content, '')), 'B'))"
)


def upgrade() -> None:
    op.execute(f"CREATE INDEX ix_knowledge_entries_fts ON knowledge_entries USING gin ({_FTS_EXPRESSION})")

    op.create_table(
        "knowledge_index_outbox",
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(length=10), nullable=False, comment="index | delete"),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["entry_id"], ["knowledge_entries.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("entry_id"),
    )
    op.create_index("ix_knowledge_index_outbox_org_id", "knowledge_index_outbox", ["org_id"])
    op.create_index("ix_knowledge_index_outbox_next_attempt_at", "knowledge_index_outbox", ["next_attempt_at"])


def downgrade() -> None:
    op.drop_index("ix_knowledge_index_outbox_next_attempt_at", table_name="knowledge_index_outbox")
    op.drop_index("ix_knowledge_index_outbox_org_id", table_name="knowledge_index_outbox")
    op.drop_table("knowledge_index_outbox")
    op.execute("DROP INDEX IF EXISTS ix_knowledge_entries_fts")
