"""P-13: widen the ``book_type`` enum (slot 16).

``book_type`` is the Postgres enum behind ``book_series.book_type`` and the
other specialty tables that name a book type (provenance, batch jobs,
fingerprints, originality reports, bundles, preflights, accessibility
variants). Migration 019 created it with ``childrens``, ``coloring`` and
``puzzle`` only, while the model also maps ``comic`` and ``cookbook`` -- so a
comic or cookbook row could not be written on Postgres at all. P-10 also
needs ``book_series`` to hold general trade series (fiction / non-fiction,
the KENP read-through case).

upgrade: add ``comic``, ``cookbook``, ``fiction``, ``nonfiction``.
downgrade: rebuild the type with the original three values. It refuses (and
changes nothing) if any row still uses an added value, rather than deleting
or rewriting that data.

Revision ID: 042_slot_16
Revises: 041_slot_15
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "042_slot_16"
down_revision = "041_slot_15"
branch_labels = None
depends_on = None

ORIGINAL_VALUES = ("childrens", "coloring", "puzzle")
ADDED_VALUES = ("comic", "cookbook", "fiction", "nonfiction")


def _book_type_columns(bind) -> list[tuple[str, str]]:
    rows = bind.execute(
        sa.text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE udt_name = 'book_type' AND table_schema = current_schema() "
            "ORDER BY table_name, column_name"
        )
    )
    return [(r[0], r[1]) for r in rows]


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for value in ADDED_VALUES:
        op.execute(f"ALTER TYPE book_type ADD VALUE IF NOT EXISTS '{value}'")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    columns = _book_type_columns(bind)
    added = ", ".join(f"'{v}'" for v in ADDED_VALUES)
    for table, column in columns:
        in_use = bind.execute(sa.text(f'SELECT 1 FROM "{table}" WHERE "{column}"::text IN ({added}) LIMIT 1')).first()
        if in_use:
            raise RuntimeError(
                f"Cannot downgrade 042: {table}.{column} still holds book_type values "
                f"added by this migration ({added}). Move or delete those rows first."
            )
    op.execute("ALTER TYPE book_type RENAME TO book_type_042_old")
    original = ", ".join(f"'{v}'" for v in ORIGINAL_VALUES)
    op.execute(f"CREATE TYPE book_type AS ENUM ({original})")
    for table, column in columns:
        op.execute(f'ALTER TABLE "{table}" ALTER COLUMN "{column}" TYPE book_type USING "{column}"::text::book_type')
    op.execute("DROP TYPE book_type_042_old")
