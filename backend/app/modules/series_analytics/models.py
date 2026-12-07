"""SQLAlchemy models for the series_analytics module (P-10 / roadmap P-25).

Why this module owns a table at all
-----------------------------------
The series itself is the existing specialty ``book_series`` row
(``app.modules.specialty.models.shared.BookSeries``); this module does not
create a competing series table. But ``book_series`` cannot answer the
question read-through needs -- *which sales rows belong to volume 1, 2, 3* --
because:

* it has no link to ``books``, the table ``sales_data`` and
  ``royalty_records`` attribute sales to (its volumes are specialty
  ``coloring_books`` / bundle id lists, neither of which carries sales);
* it stores no volume order (``series_manager.add_volume`` only increments
  ``volume_count``; nothing records which book became which volume).

Adding those columns to the specialty models is P-13's territory, so this
module keeps the ordered membership in its own table: one row per
(series, book) with the book's 1-based position in the series. It holds no
copy of the series' name or type -- those are always read from
``book_series``.
"""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Integer, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.database import TenantModel


class SeriesBookLink(TenantModel):
    """A book's position in a specialty ``book_series`` (1 = first in series)."""

    __tablename__ = "series_book_links"

    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    book_series_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("book_series.id", ondelete="CASCADE"), nullable=False, index=True
    )
    book_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("books.id", ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        UniqueConstraint("book_series_id", "position", name="uq_series_book_links_series_position"),
        UniqueConstraint("book_series_id", "book_id", name="uq_series_book_links_series_book"),
    )
