"""Royalty reads: records, per-book and per-platform breakdowns, monthly series.

Rows come from ``royalty_records`` (written only by the unified importer in
``app.modules.analytics.royalty_importer``). Every query names ``org_id``
explicitly on top of the tenant guard. Money is ``Decimal`` throughout and is
summed per currency -- the API never adds USD to GBP.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.analytics.models import RoyaltyRecord
from app.modules.analytics.royalty_importer import book_reference
from app.modules.royalties.schemas import (
    BookBreakdownResponse,
    BookBreakdownRow,
    BreakdownWindow,
    MoneyTotal,
    MonthlyPoint,
    PlatformBreakdownResponse,
    PlatformBreakdownRow,
    RoyaltyRecordOut,
    RoyaltyRecordPage,
    RoyaltySummaryResponse,
)

_ZERO = Decimal("0.00")


def to_utc(value: datetime) -> datetime:
    """Royalty timestamps as UTC (SQLite returns naive values, Postgres local time)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def month_key(value: datetime) -> str:
    return to_utc(value).strftime("%Y-%m")


def _window_filters(start: date | None, end: date | None) -> list[Any]:
    filters: list[Any] = []
    if start is not None:
        filters.append(RoyaltyRecord.period_start >= datetime.combine(start, time.min, tzinfo=UTC))
    if end is not None:
        filters.append(RoyaltyRecord.period_start < datetime.combine(end + timedelta(days=1), time.min, tzinfo=UTC))
    return filters


def _base_filters(org_id: uuid.UUID) -> list[Any]:
    return [RoyaltyRecord.org_id == org_id, RoyaltyRecord.deleted_at.is_(None)]


async def list_records(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    platform: str | None = None,
    start: date | None = None,
    end: date | None = None,
    limit: int = 50,
    offset: int = 0,
) -> RoyaltyRecordPage:
    filters = _base_filters(org_id) + _window_filters(start, end)
    if platform:
        filters.append(RoyaltyRecord.platform == platform)
    total = (await db.execute(select(func.count()).select_from(RoyaltyRecord).where(*filters))).scalar_one()
    rows = (
        await db.execute(
            select(RoyaltyRecord)
            .where(*filters)
            .order_by(RoyaltyRecord.period_start.desc(), RoyaltyRecord.title, RoyaltyRecord.id)
            .limit(limit)
            .offset(offset)
        )
    ).scalars()
    return RoyaltyRecordPage(
        items=[RoyaltyRecordOut.model_validate(r) for r in rows], total=int(total), limit=limit, offset=offset
    )


@dataclass
class _Acc:
    net: Decimal = _ZERO
    gross: Decimal = _ZERO
    units: int = 0
    records: int = 0
    platforms: set[str] = field(default_factory=set)
    books: set[str] = field(default_factory=set)
    title: str = ""
    isbn: str | None = None
    asin: str | None = None
    book_id: uuid.UUID | None = None


async def _grouped_rows(db: AsyncSession, org_id: uuid.UUID, start: date | None, end: date | None) -> Iterable[Any]:
    """Sums grouped by everything a breakdown can be keyed on."""
    stmt = (
        select(
            RoyaltyRecord.platform,
            RoyaltyRecord.currency,
            RoyaltyRecord.book_id,
            RoyaltyRecord.isbn,
            RoyaltyRecord.asin,
            RoyaltyRecord.title,
            func.coalesce(func.sum(RoyaltyRecord.net_revenue), 0).label("net"),
            func.coalesce(func.sum(RoyaltyRecord.gross_revenue), 0).label("gross"),
            func.coalesce(func.sum(RoyaltyRecord.net_units), 0).label("units"),
            func.count(RoyaltyRecord.id).label("records"),
        )
        .where(*_base_filters(org_id), *_window_filters(start, end))
        .group_by(
            RoyaltyRecord.platform,
            RoyaltyRecord.currency,
            RoyaltyRecord.book_id,
            RoyaltyRecord.isbn,
            RoyaltyRecord.asin,
            RoyaltyRecord.title,
        )
    )
    return (await db.execute(stmt)).all()


def _dec(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def _row_book_ref(row: Any) -> str:
    if row.book_id is not None:
        return f"book:{row.book_id}"
    return book_reference({"isbn": row.isbn, "asin": row.asin, "title": row.title})


def _totals(rows: Iterable[Any]) -> list[MoneyTotal]:
    acc: dict[str, _Acc] = defaultdict(_Acc)
    for row in rows:
        a = acc[row.currency]
        a.net += _dec(row.net)
        a.gross += _dec(row.gross)
        a.units += int(row.units or 0)
        a.records += int(row.records or 0)
    return [
        MoneyTotal(currency=cur, net_revenue=a.net, gross_revenue=a.gross, net_units=a.units, records=a.records)
        for cur, a in sorted(acc.items(), key=lambda kv: (-kv[1].net, kv[0]))
    ]


async def book_breakdown(
    db: AsyncSession, org_id: uuid.UUID, *, start: date | None = None, end: date | None = None
) -> BookBreakdownResponse:
    rows = list(await _grouped_rows(db, org_id, start, end))
    acc: dict[tuple[str, str], _Acc] = defaultdict(_Acc)
    for row in rows:
        a = acc[(_row_book_ref(row), row.currency)]
        a.net += _dec(row.net)
        a.gross += _dec(row.gross)
        a.units += int(row.units or 0)
        a.platforms.add(row.platform)
        a.title = a.title or row.title
        a.isbn = a.isbn or row.isbn
        a.asin = a.asin or row.asin
        a.book_id = a.book_id or row.book_id
    out = [
        BookBreakdownRow(
            book_ref=ref,
            book_id=a.book_id,
            title=a.title,
            isbn=a.isbn,
            asin=a.asin,
            currency=currency,
            net_revenue=a.net,
            gross_revenue=a.gross,
            net_units=a.units,
            platforms=sorted(a.platforms),
        )
        for (ref, currency), a in acc.items()
    ]
    out.sort(key=lambda r: (r.currency, -r.net_revenue, r.title))
    return BookBreakdownResponse(window=BreakdownWindow(start=start, end=end), rows=out, totals=_totals(rows))


async def platform_breakdown(
    db: AsyncSession, org_id: uuid.UUID, *, start: date | None = None, end: date | None = None
) -> PlatformBreakdownResponse:
    rows = list(await _grouped_rows(db, org_id, start, end))
    acc: dict[tuple[str, str], _Acc] = defaultdict(_Acc)
    for row in rows:
        a = acc[(row.platform, row.currency)]
        a.net += _dec(row.net)
        a.gross += _dec(row.gross)
        a.units += int(row.units or 0)
        a.records += int(row.records or 0)
        a.books.add(_row_book_ref(row))
    out = [
        PlatformBreakdownRow(
            platform=platform,
            currency=currency,
            net_revenue=a.net,
            gross_revenue=a.gross,
            net_units=a.units,
            books=len(a.books),
            records=a.records,
        )
        for (platform, currency), a in acc.items()
    ]
    out.sort(key=lambda r: (r.currency, -r.net_revenue, r.platform))
    return PlatformBreakdownResponse(window=BreakdownWindow(start=start, end=end), rows=out, totals=_totals(rows))


async def monthly_revenue(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    start: date | None = None,
    end: date | None = None,
    book_ids: set[uuid.UUID] | None = None,
) -> dict[tuple[str, str], tuple[Decimal, int]]:
    """``{(currency, 'YYYY-MM'): (net_revenue, net_units)}`` from royalty history.

    Grouped by ``period_start`` in SQL, bucketed into UTC months here (the
    bucketing is dialect-independent; the row count is bounded by distinct
    period starts, not by records).
    """
    stmt = (
        select(
            RoyaltyRecord.currency,
            RoyaltyRecord.period_start,
            func.coalesce(func.sum(RoyaltyRecord.net_revenue), 0).label("net"),
            func.coalesce(func.sum(RoyaltyRecord.net_units), 0).label("units"),
        )
        .where(*_base_filters(org_id), *_window_filters(start, end))
        .group_by(RoyaltyRecord.currency, RoyaltyRecord.period_start)
    )
    if book_ids is not None:
        stmt = stmt.where(RoyaltyRecord.book_id.in_(book_ids))
    series: dict[tuple[str, str], tuple[Decimal, int]] = {}
    for row in (await db.execute(stmt)).all():
        key = (row.currency, month_key(row.period_start))
        net, units = series.get(key, (_ZERO, 0))
        series[key] = (net + _dec(row.net), units + int(row.units or 0))
    return series


async def summary(
    db: AsyncSession, org_id: uuid.UUID, *, start: date | None = None, end: date | None = None
) -> RoyaltySummaryResponse:
    rows = list(await _grouped_rows(db, org_id, start, end))
    series = await monthly_revenue(db, org_id, start=start, end=end)
    monthly = [
        MonthlyPoint(month=month, currency=currency, net_revenue=net, net_units=units)
        for (currency, month), (net, units) in sorted(series.items(), key=lambda kv: (kv[0][1], kv[0][0]))
    ]
    return RoyaltySummaryResponse(
        window=BreakdownWindow(start=start, end=end), totals=_totals(rows), monthly=monthly, has_data=bool(rows)
    )
