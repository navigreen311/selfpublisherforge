"""Royalty records: natural key for idempotent import (P-05, T-018).

Fills migration slot 06 for P-05.

Adds ``royalty_records.natural_key`` (SHA-256 hex of ``platform | book
reference | marketplace | format | period start | currency``, computed by
``app.modules.analytics.royalty_importer.natural_key``) and a unique
constraint on ``(org_id, natural_key)``. The importer upserts by that key, so
re-importing a report updates rows instead of duplicating them.

Backfill: every live row gets its key, computed here with a frozen copy of
the importer's function (a migration must not change meaning when app code
does). Where existing rows already collide -- the same report imported more
than once before this migration -- only the most recently created row is
keyed; the older duplicates keep ``natural_key = NULL`` and are counted in
the migration log. Nothing is deleted: removing financial rows is a decision
for the organisation, not for a schema change.

Revision ID: 032_slot_06
Revises: 031_slot_05
Create Date: 2026-12-03
"""

import hashlib
import logging
import re
from datetime import UTC, date, datetime

import sqlalchemy as sa
from alembic import op

revision = "032_slot_06"
down_revision = "031_slot_05"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")


def _book_reference(isbn: str | None, asin: str | None, title: str | None) -> str:
    digits = re.sub(r"[^0-9Xx]", "", isbn or "")[:20].upper()
    if digits:
        return f"isbn:{digits}"
    if (asin or "").strip():
        return f"asin:{asin.strip().upper()}"  # type: ignore[union-attr]
    return f"title:{' '.join((title or '').split()).casefold()}"


def _natural_key(row: sa.Row) -> str:
    period = row.period_start
    if isinstance(period, datetime) and period.tzinfo is not None:
        # The importer keys on the UTC date; the session may hand back local time.
        period = period.astimezone(UTC)
    period_date = period.date() if isinstance(period, datetime) else period
    assert isinstance(period_date, date)
    parts = (
        str(row.platform),
        _book_reference(row.isbn, row.asin, row.title),
        str(row.marketplace or "").strip().casefold(),
        str(row.format_type or "ebook"),
        period_date.isoformat(),
        str(row.currency or "USD").strip().upper(),
    )
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def upgrade() -> None:
    op.add_column("royalty_records", sa.Column("natural_key", sa.String(length=64), nullable=True))

    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, org_id, platform, isbn, asin, title, marketplace, format_type, "
            "period_start, currency FROM royalty_records "
            "WHERE deleted_at IS NULL ORDER BY created_at DESC, id"
        )
    ).fetchall()
    seen: set[tuple[str, str]] = set()
    keyed: list[dict[str, str]] = []
    duplicates = 0
    for row in rows:
        key = _natural_key(row)
        marker = (str(row.org_id), key)
        if marker in seen:
            duplicates += 1
            continue
        seen.add(marker)
        keyed.append({"id": str(row.id), "key": key})
    for start in range(0, len(keyed), 1000):
        bind.execute(
            sa.text("UPDATE royalty_records SET natural_key = :key WHERE id = CAST(:id AS uuid)"),
            keyed[start : start + 1000],
        )
    if duplicates:
        logger.warning(
            "royalty_records: %d older duplicate row(s) left without a natural_key (not deleted)", duplicates
        )

    op.create_unique_constraint("uq_royalty_records_org_natural_key", "royalty_records", ["org_id", "natural_key"])


def downgrade() -> None:
    op.drop_constraint("uq_royalty_records_org_natural_key", "royalty_records", type_="unique")
    op.drop_column("royalty_records", "natural_key")
