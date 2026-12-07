"""Series read-through analytics (P-10 / roadmap P-25).

The series of record is the specialty ``book_series`` row; its ordered books
come from ``series_book_links`` (see models.py for why). Sales are read, never
written, from the analytics tables:

* ``sales_data`` -- daily rows with ``units`` and ``kenp_read`` per book;
* ``royalty_records`` -- imported statements with ``net_units`` per book,
  used only for a window in which no series book has any ``sales_data`` row,
  so the two sources are never added together (P-05 may populate one from the
  other; summing them would double count).

Method (also returned on every response, and shown in the UI):

    readers(N)  = net units of book N
                  + KENP pages read of book N / KENP page count of book N
    read_through_from_book_one(N) = readers(N) / readers(1)
    read_through_from_previous(N) = readers(N) / readers(N-1)

all over the same calendar window. When the inputs cannot support a ratio the
response carries ``state = "insufficient_data"`` with a reason instead of a
number: fewer than two books, no sales in the window, book 1 below the
minimum sample, or KENP pages for a book whose page count is unknown.

A ratio above 1 is reported as it is (a later book can outsell book 1, e.g.
when it is promoted on its own); it is not capped.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Book, Project
from app.modules.analytics.models import RoyaltyRecord, SalesData
from app.modules.series_analytics import schemas
from app.modules.series_analytics.models import SeriesBookLink
from app.modules.specialty.models.shared import BookSeries

MIN_BOOK_ONE_READERS = 10
"""Below this many book-1 readers in a window, a ratio is noise: no number."""

PAGE_COUNT_KEYS = ("kenp_page_count", "kenpc", "page_count")
"""Book metadata keys read, in order, for the KENP page count."""

MAX_WINDOW_DAYS = 365
MAX_WINDOWS = 12

# Reasons (stable strings the UI translates).
R_FEWER_THAN_TWO = "fewer_than_two_books"
R_NO_SALES = "no_sales_data"
R_BOOK_ONE_UNKNOWN = "book_one_readers_unknown"
R_BELOW_MINIMUM = "book_one_below_minimum"
R_PAGE_COUNT = "kenp_page_count_unknown"
R_PREVIOUS_UNKNOWN = "previous_book_readers_unknown"
R_PREVIOUS_ZERO = "previous_book_has_no_readers"


class SeriesNotFoundError(LookupError):
    """The series does not exist in the caller's organisation."""


class InvalidBooksError(ValueError):
    """Book ids that are duplicated or not books of the caller's organisation."""


def method() -> schemas.Method:
    return schemas.Method(
        readers=(
            "readers(N) = net units of book N + KENP pages read of book N / KENP page count of book N "
            "(KENP page count from the book's metadata: kenp_page_count, kenpc or page_count)"
        ),
        read_through_from_book_one="readers(N) / readers(1), both counted over the same window",
        read_through_from_previous="readers(N) / readers(N-1), both counted over the same window",
        window=(
            "consecutive calendar windows of window_days days ending on the end date (inclusive); "
            "sales_data rows by their date, royalty_records rows by their period_start"
        ),
        data_source=(
            "sales_data (units + KENP) when any book in the series has a sales_data row in the window; "
            "otherwise royalty_records net units (no KENP); never both added together"
        ),
        minimum_book_one_readers=MIN_BOOK_ONE_READERS,
        notes=[
            "A window with fewer than two books, no sales, or fewer book-1 readers than the minimum "
            "reports insufficient_data instead of a rate.",
            "KENP pages for a book with no known page count make that book's readers unknown, " "not zero.",
            "Rates above 1 are reported as they are (a later book outsold book 1 in that window).",
        ],
    )


def _page_count(metadata: dict[str, Any] | None) -> int | None:
    if not isinstance(metadata, dict):
        return None
    for key in PAGE_COUNT_KEYS:
        value = metadata.get(key)
        try:
            n = int(value) if value is not None and not isinstance(value, bool) else 0
        except (TypeError, ValueError):
            n = 0
        if n > 0:
            return n
    return None


def _ratio(num: float | None, den: float | None) -> float | None:
    if num is None or den is None or den <= 0:
        return None
    return round(num / den, 4)


@dataclass(frozen=True)
class _Book:
    position: int
    book_id: uuid.UUID
    title: str
    page_count: int | None

    def as_schema(self) -> schemas.SeriesBook:
        return schemas.SeriesBook(
            position=self.position, book_id=self.book_id, title=self.title, kenp_page_count=self.page_count
        )


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


async def _get_series(db: AsyncSession, org_id: uuid.UUID, series_id: uuid.UUID) -> BookSeries:
    row = (
        await db.execute(
            select(BookSeries).where(
                BookSeries.id == series_id, BookSeries.org_id == org_id, BookSeries.deleted_at.is_(None)
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise SeriesNotFoundError(str(series_id))
    return row


def _org_books_stmt(org_id: uuid.UUID):  # type: ignore[no-untyped-def]
    # ``books`` is not a tenant table: its org is its project's org.
    return (
        select(Book.id, Book.title, Book.metadata_)
        .join(Project, Project.id == Book.project_id)
        .where(Project.org_id == org_id, Project.deleted_at.is_(None), Book.deleted_at.is_(None))
    )


async def _ordered_books(db: AsyncSession, org_id: uuid.UUID, series_id: uuid.UUID) -> list[_Book]:
    stmt = (
        _org_books_stmt(org_id)
        .add_columns(SeriesBookLink.position)
        .join(SeriesBookLink, SeriesBookLink.book_id == Book.id)
        .where(
            SeriesBookLink.book_series_id == series_id,
            SeriesBookLink.org_id == org_id,
            SeriesBookLink.deleted_at.is_(None),
        )
        .order_by(SeriesBookLink.position)
    )
    rows = (await db.execute(stmt)).all()
    return [
        _Book(position=i, book_id=r.id, title=r.title, page_count=_page_count(r.metadata_))
        for i, r in enumerate(rows, start=1)
    ]


def _summary(series: BookSeries, book_count: int) -> schemas.SeriesSummary:
    book_type = series.book_type
    return schemas.SeriesSummary(
        id=series.id,
        name=series.name,
        book_type=getattr(book_type, "value", None) or str(book_type),
        book_count=book_count,
    )


async def _sales_by_book(
    db: AsyncSession, org_id: uuid.UUID, book_ids: Sequence[uuid.UUID], start: dt.datetime, end: dt.datetime
) -> dict[uuid.UUID, tuple[int, int]]:
    rows = (
        await db.execute(
            select(SalesData.book_id, func.sum(SalesData.units), func.sum(SalesData.kenp_read))
            .where(
                SalesData.org_id == org_id,
                SalesData.book_id.in_(book_ids),
                SalesData.date >= start,
                SalesData.date < end,
                SalesData.deleted_at.is_(None),
            )
            .group_by(SalesData.book_id)
        )
    ).all()
    return {r[0]: (int(r[1] or 0), int(r[2] or 0)) for r in rows}


async def _royalties_by_book(
    db: AsyncSession, org_id: uuid.UUID, book_ids: Sequence[uuid.UUID], start: dt.datetime, end: dt.datetime
) -> dict[uuid.UUID, tuple[int, int]]:
    rows = (
        await db.execute(
            select(RoyaltyRecord.book_id, func.sum(RoyaltyRecord.net_units))
            .where(
                RoyaltyRecord.org_id == org_id,
                RoyaltyRecord.book_id.in_(book_ids),
                RoyaltyRecord.period_start >= start,
                RoyaltyRecord.period_start < end,
                RoyaltyRecord.deleted_at.is_(None),
            )
            .group_by(RoyaltyRecord.book_id)
        )
    ).all()
    return {r[0]: (int(r[1] or 0), 0) for r in rows if r[0] is not None}


def _bounds(end: dt.date, window_days: int, windows: int) -> list[tuple[dt.date, dt.date]]:
    """``windows`` consecutive inclusive (first, last) day ranges, oldest first."""
    out = []
    for i in range(windows - 1, -1, -1):
        last = end - dt.timedelta(days=i * window_days)
        out.append((last - dt.timedelta(days=window_days - 1), last))
    return out


def _at_midnight(day: dt.date) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC)


async def _window(
    db: AsyncSession, org_id: uuid.UUID, books: list[_Book], first: dt.date, last: dt.date
) -> schemas.WindowResult:
    start, stop = _at_midnight(first), _at_midnight(last + dt.timedelta(days=1))
    ids = [b.book_id for b in books]
    source: schemas.DataSource = "none"
    figures: dict[uuid.UUID, tuple[int, int]] = {}
    if ids:
        figures = await _sales_by_book(db, org_id, ids, start, stop)
        if figures:
            source = "sales_data"
        else:
            figures = await _royalties_by_book(db, org_id, ids, start, stop)
            source = "royalty_records" if figures else "none"

    readers: list[float | None] = []
    book_reasons: list[str | None] = []
    for b in books:
        units, kenp = figures.get(b.book_id, (0, 0))
        if kenp > 0 and b.page_count is None:
            readers.append(None)
            book_reasons.append(R_PAGE_COUNT)
        else:
            readers.append(units + (kenp / b.page_count if kenp and b.page_count else 0))
            book_reasons.append(None)

    window_reason: str | None = None
    if len(books) < 2:
        window_reason = R_FEWER_THAN_TWO
    elif source == "none":
        window_reason = R_NO_SALES
    elif readers[0] is None:
        window_reason = R_BOOK_ONE_UNKNOWN
    elif readers[0] < MIN_BOOK_ONE_READERS:
        window_reason = R_BELOW_MINIMUM

    steps: list[schemas.BookStep] = []
    for i, b in enumerate(books):
        units, kenp = figures.get(b.book_id, (0, 0))
        r = readers[i]
        reason = window_reason or book_reasons[i]
        from_one = from_prev = None
        if reason is None:
            from_one = _ratio(r, readers[0])
            if i > 0:
                prev = readers[i - 1]
                if prev is None:
                    reason = R_PREVIOUS_UNKNOWN
                elif prev <= 0:
                    reason = R_PREVIOUS_ZERO
                else:
                    from_prev = _ratio(r, prev)
        steps.append(
            schemas.BookStep(
                position=b.position,
                book_id=b.book_id,
                title=b.title,
                units=units,
                kenp_pages_read=kenp,
                readers=round(r, 2) if r is not None else None,
                read_through_from_book_one=from_one,
                read_through_from_previous=from_prev,
                # A step whose from-book-one rate exists is usable even when
                # its from-previous rate is not; the reason says what is missing.
                state="ok" if from_one is not None else "insufficient_data",
                reason=reason,
            )
        )

    series_rt = steps[-1].read_through_from_book_one if window_reason is None and steps else None
    return schemas.WindowResult(
        start=first,
        end=last,
        data_source=source,
        state="ok" if window_reason is None else "insufficient_data",
        reason=window_reason,
        book_one_readers=round(readers[0], 2) if readers and readers[0] is not None else None,
        series_read_through=series_rt,
        steps=steps,
    )


async def read_through(
    db: AsyncSession,
    org_id: uuid.UUID,
    series_id: uuid.UUID,
    *,
    window_days: int = 90,
    windows: int = 4,
    end: dt.date | None = None,
) -> schemas.ReadThroughResponse:
    series = await _get_series(db, org_id, series_id)
    books = await _ordered_books(db, org_id, series_id)
    end = end or dt.datetime.now(dt.UTC).date()
    trend = [await _window(db, org_id, books, first, last) for first, last in _bounds(end, window_days, windows)]
    latest = trend[-1]
    return schemas.ReadThroughResponse(
        series=_summary(series, len(books)),
        method=method(),
        books=[b.as_schema() for b in books],
        state=latest.state,
        reason=latest.reason,
        latest=latest,
        trend=trend,
    )


async def list_series(
    db: AsyncSession, org_id: uuid.UUID, *, window_days: int = 90, end: dt.date | None = None
) -> schemas.SeriesListResponse:
    rows = (
        (
            await db.execute(
                select(BookSeries)
                .where(BookSeries.org_id == org_id, BookSeries.deleted_at.is_(None))
                .order_by(BookSeries.name)
            )
        )
        .scalars()
        .all()
    )
    end = end or dt.datetime.now(dt.UTC).date()
    first, last = _bounds(end, window_days, 1)[0]
    items = []
    for series in rows:
        books = await _ordered_books(db, org_id, series.id)
        w = await _window(db, org_id, books, first, last)
        items.append(
            schemas.SeriesListItem(
                **_summary(series, len(books)).model_dump(),
                state=w.state,
                reason=w.reason,
                series_read_through=w.series_read_through,
                window_days=window_days,
            )
        )
    return schemas.SeriesListResponse(items=items, method=method())


async def get_books(db: AsyncSession, org_id: uuid.UUID, series_id: uuid.UUID) -> schemas.SeriesBooksResponse:
    series = await _get_series(db, org_id, series_id)
    books = await _ordered_books(db, org_id, series_id)
    return schemas.SeriesBooksResponse(series=_summary(series, len(books)), books=[b.as_schema() for b in books])


async def candidate_books(db: AsyncSession, org_id: uuid.UUID) -> schemas.CandidateBooksResponse:
    rows = (await db.execute(_org_books_stmt(org_id).order_by(Book.title).limit(500))).all()
    return schemas.CandidateBooksResponse(
        items=[
            schemas.CandidateBook(book_id=r.id, title=r.title, kenp_page_count=_page_count(r.metadata_)) for r in rows
        ]
    )


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


async def set_books(
    db: AsyncSession, org_id: uuid.UUID, series_id: uuid.UUID, book_ids: Sequence[uuid.UUID]
) -> schemas.SeriesBooksResponse:
    """Replace the series' ordered books. ``book_ids[0]`` becomes book 1."""
    series = await _get_series(db, org_id, series_id)
    if len(set(book_ids)) != len(book_ids):
        raise InvalidBooksError("a book can appear only once in a series")
    if book_ids:
        found = {r.id for r in (await db.execute(_org_books_stmt(org_id).where(Book.id.in_(book_ids)))).all()}
        missing = [str(b) for b in book_ids if b not in found]
        if missing:
            # Same message whether the book is another org's or does not exist.
            raise InvalidBooksError(f"unknown book ids: {', '.join(missing)}")

    await db.execute(
        delete(SeriesBookLink).where(SeriesBookLink.org_id == org_id, SeriesBookLink.book_series_id == series_id)
    )
    await db.flush()
    for position, book_id in enumerate(book_ids, start=1):
        db.add(SeriesBookLink(org_id=org_id, book_series_id=series_id, book_id=book_id, position=position))
    await db.flush()
    books = await _ordered_books(db, org_id, series_id)
    return schemas.SeriesBooksResponse(series=_summary(series, len(books)), books=[b.as_schema() for b in books])
