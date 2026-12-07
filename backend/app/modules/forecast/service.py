"""Revenue forecast from royalty history (P-05, roadmap P-24).

Method: ``linear_trend_ols``
---------------------------
1. Build the monthly net-revenue series (one currency) from
   ``royalty_records`` -- months are UTC calendar months of each record's
   reported sales period.
2. The input window ends at the latest month with imported royalties for the
   organisation (not "today": a forecast must not silently treat months that
   were never imported as zero sales) and reaches back ``window_months``
   months, or to the first month with data if that is later. Months inside
   the window with no records count as zero.
3. If the window holds fewer than ``MIN_HISTORY_MONTHS`` months, the result is
   ``insufficient_data`` with no projected figures.
4. Otherwise fit an ordinary-least-squares line ``revenue = a + b * month``
   over the window and extend it ``horizon_months`` months past the window
   end. Projections are floored at zero and rounded half-up to cents.

No seasonality, no confidence interval: the response says exactly this, and
the UI repeats it next to the numbers.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.analytics.models import RoyaltyRecord
from app.modules.analytics.royalty_importer import book_reference
from app.modules.forecast.schemas import (
    BookForecast,
    BookForecastsResponse,
    Forecast,
    InputWindow,
    MonthAmount,
    PortfolioForecastResponse,
)
from app.modules.royalties.service import month_key

METHOD = "linear_trend_ols"
MIN_HISTORY_MONTHS = 6
DEFAULT_WINDOW_MONTHS = 12
DEFAULT_HORIZON_MONTHS = 3
MAX_BOOKS = 200

_CENTS = Decimal("0.01")
_ZERO = Decimal("0.00")


def method_description(window_months: int, horizon_months: int) -> str:
    return (
        f"Linear trend (ordinary least squares) fitted to monthly net royalties over the trailing "
        f"{window_months} months ending at the latest month with imported royalties; months with no records "
        f"inside that window count as zero. Projected {horizon_months} month(s) ahead, floored at zero. "
        f"Needs at least {MIN_HISTORY_MONTHS} months of history. No seasonality or confidence interval."
    )


def _month_index(month: str) -> int:
    year, mon = month.split("-")
    return int(year) * 12 + int(mon) - 1


def _month_label(index: int) -> str:
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def _q(value: Decimal) -> Decimal:
    return value.quantize(_CENTS, rounding=ROUND_HALF_UP)


def project(
    series: dict[str, Decimal],
    *,
    currency: str,
    window_end: str | None,
    window_months: int,
    horizon_months: int,
) -> Forecast:
    """Fit and project one monthly series. ``window_end`` is the last month to use."""
    description = method_description(window_months, horizon_months)
    base: dict[str, Any] = {
        "currency": currency,
        "method": METHOD,
        "method_description": description,
        "window_months_requested": window_months,
        "min_history_months": MIN_HISTORY_MONTHS,
    }
    if not series or window_end is None:
        return Forecast(
            status="insufficient_data",
            input_window=None,
            months_of_history=0,
            history=[],
            projections=None,
            projected_total=None,
            trend_per_month=None,
            message=f"Not enough data: no royalty history in {currency}. Import at least "
            f"{MIN_HISTORY_MONTHS} months of royalty reports to see a forecast.",
            **base,
        )

    end = _month_index(window_end)
    first_with_data = min(_month_index(m) for m in series)
    start = max(end - window_months + 1, first_with_data)
    months = list(range(start, end + 1)) if start <= end else []
    history = [MonthAmount(month=_month_label(i), net_revenue=_q(series.get(_month_label(i), _ZERO))) for i in months]
    window = InputWindow(start=_month_label(start), end=_month_label(end), months=len(months)) if months else None

    if len(months) < MIN_HISTORY_MONTHS:
        return Forecast(
            status="insufficient_data",
            input_window=window,
            months_of_history=len(months),
            history=history,
            projections=None,
            projected_total=None,
            trend_per_month=None,
            message=f"Not enough data: {len(months)} month(s) of royalty history in the window, "
            f"at least {MIN_HISTORY_MONTHS} needed for a forecast.",
            **base,
        )

    n = Decimal(len(months))
    xs = [Decimal(i) for i in range(len(months))]
    ys = [h.net_revenue for h in history]
    mean_x = sum(xs, _ZERO) / n
    mean_y = sum(ys, _ZERO) / n
    sxx = sum(((x - mean_x) ** 2 for x in xs), _ZERO)
    sxy = sum(((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True)), _ZERO)
    slope = sxy / sxx if sxx else _ZERO
    intercept = mean_y - slope * mean_x

    projections = []
    for step in range(horizon_months):
        x = Decimal(len(months) + step)
        value = max(intercept + slope * x, _ZERO)
        projections.append(MonthAmount(month=_month_label(end + 1 + step), net_revenue=_q(value)))
    return Forecast(
        status="ok",
        input_window=window,
        months_of_history=len(months),
        history=history,
        projections=projections,
        projected_total=sum((p.net_revenue for p in projections), _ZERO),
        trend_per_month=_q(slope),
        **base,
    )


async def _currency_series(db: AsyncSession, org_id: uuid.UUID) -> dict[str, dict[str, Decimal]]:
    """``{currency: {'YYYY-MM': net}}`` for the whole org."""
    rows = (
        await db.execute(
            select(
                RoyaltyRecord.currency,
                RoyaltyRecord.period_start,
                func.coalesce(func.sum(RoyaltyRecord.net_revenue), 0).label("net"),
            )
            .where(RoyaltyRecord.org_id == org_id, RoyaltyRecord.deleted_at.is_(None))
            .group_by(RoyaltyRecord.currency, RoyaltyRecord.period_start)
        )
    ).all()
    out: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: _ZERO))
    for row in rows:
        out[row.currency.upper()][month_key(row.period_start)] += Decimal(str(row.net))
    return out


def _latest_month(all_series: dict[str, dict[str, Decimal]]) -> str | None:
    months = [m for series in all_series.values() for m in series]
    return max(months) if months else None


async def portfolio_forecast(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    currency: str = "USD",
    window_months: int = DEFAULT_WINDOW_MONTHS,
    horizon_months: int = DEFAULT_HORIZON_MONTHS,
) -> PortfolioForecastResponse:
    currency = currency.upper()
    all_series = await _currency_series(db, org_id)
    series = dict(all_series.get(currency, {}))
    result = project(
        series,
        currency=currency,
        window_end=_latest_month(all_series) if series else None,
        window_months=window_months,
        horizon_months=horizon_months,
    )
    return PortfolioForecastResponse(**result.model_dump(), available_currencies=sorted(all_series))


async def book_forecasts(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    currency: str = "USD",
    window_months: int = DEFAULT_WINDOW_MONTHS,
    horizon_months: int = DEFAULT_HORIZON_MONTHS,
) -> BookForecastsResponse:
    currency = currency.upper()
    all_series = await _currency_series(db, org_id)
    window_end = _latest_month(all_series)

    rows = (
        await db.execute(
            select(
                RoyaltyRecord.book_id,
                RoyaltyRecord.isbn,
                RoyaltyRecord.asin,
                RoyaltyRecord.title,
                RoyaltyRecord.period_start,
                func.coalesce(func.sum(RoyaltyRecord.net_revenue), 0).label("net"),
            )
            .where(
                RoyaltyRecord.org_id == org_id,
                RoyaltyRecord.deleted_at.is_(None),
                func.upper(RoyaltyRecord.currency) == currency,
            )
            .group_by(
                RoyaltyRecord.book_id,
                RoyaltyRecord.isbn,
                RoyaltyRecord.asin,
                RoyaltyRecord.title,
                RoyaltyRecord.period_start,
            )
        )
    ).all()
    per_book: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: _ZERO))
    meta: dict[str, tuple[uuid.UUID | None, str]] = {}
    totals: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    for row in rows:
        ref = (
            f"book:{row.book_id}"
            if row.book_id is not None
            else book_reference({"isbn": row.isbn, "asin": row.asin, "title": row.title})
        )
        net = Decimal(str(row.net))
        per_book[ref][month_key(row.period_start)] += net
        totals[ref] += net
        meta.setdefault(ref, (row.book_id, row.title))

    books: list[BookForecast] = []
    for ref in sorted(per_book, key=lambda r: (-totals[r], meta[r][1]))[:MAX_BOOKS]:
        result = project(
            dict(per_book[ref]),
            currency=currency,
            window_end=window_end,
            window_months=window_months,
            horizon_months=horizon_months,
        )
        book_id, title = meta[ref]
        books.append(BookForecast(**result.model_dump(), book_ref=ref, book_id=book_id, title=title))

    return BookForecastsResponse(
        currency=currency,
        method=METHOD,
        method_description=method_description(window_months, horizon_months),
        window_months_requested=window_months,
        horizon_months=horizon_months,
        min_history_months=MIN_HISTORY_MONTHS,
        portfolio_window_end=window_end,
        books=books,
        available_currencies=sorted(all_series),
    )
