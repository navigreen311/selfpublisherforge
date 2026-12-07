"""Price recommendations computed from a book's own history.

Method (stated in every result as ``method``):

* **value_based / dynamic** -- group the book's imported royalty records
  (analytics ``RoyaltyRecord``, read only) by list price over the lookback
  window, and recommend the price point that earned the most royalty per day
  of observation.
* **penetration** -- same grouping; recommend the price point that sold the
  most net units per day.
* **competitive_match** -- the latest tracked price per competitor
  (``CompetitorPrice`` rows the author recorded for this book), combined per
  the strategy's ``competitive_position``: lowest, mean, mean less
  ``below_average_amount``, mean plus ``premium_amount``, or (unset) median.
* **promotional** -- no standing recommendation: promotions are time-boxed
  price drops the author schedules explicitly.

Rules shared by all methods:

* A price point counts only with at least ``min_days_per_price`` days of
  observation (default 14); the history methods need at least two such price
  points, since one price cannot show which price earns more. Competitive
  match needs at least three competitor prices. Otherwise the result says
  ``data_state="insufficient_data"`` with the reason, and no price.
* Records with a zero list price (e.g. Kindle Unlimited page reads) are not a
  price point and are left out. Re-imported duplicates of the same period are
  counted once.
* The recommendation is clamped to the strategy's ``min_price`` /
  ``max_price`` when configured, and the result says when it was.

Every query filters on the caller's ``org_id``; a book id from another
organisation simply has no history here.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.analytics.models import RoyaltyRecord
from app.modules.pricing_automation.models import CompetitorPrice, PriceChangeHistory

DEFAULT_LOOKBACK_DAYS = 180
DEFAULT_MIN_DAYS_PER_PRICE = 14
MIN_PRICE_POINTS = 2
MIN_COMPETITOR_PRICES = 3

METHODS: dict[str, str] = {
    "value_based": "Price point with the highest royalty per day in the book's own royalty history.",
    "dynamic": "Price point with the highest royalty per day in the book's own royalty history.",
    "penetration": "Price point with the most net units sold per day in the book's own royalty history.",
    "competitive_match": "Latest tracked price per competitor for this book, combined per the strategy's "
    "competitive_position: match_lowest = lowest, at_average = mean, below_average = mean less "
    "below_average_amount, premium = mean plus premium_amount, unset = median.",
    "promotional": "No standing recommendation: promotional pricing is scheduled per promotion.",
}


@dataclass
class _PricePoint:
    price: float
    days_observed: int = 0
    net_units: int = 0
    royalty: float = 0.0
    periods: set[tuple[Any, ...]] = field(default_factory=set)

    @property
    def royalty_per_day(self) -> float:
        return self.royalty / self.days_observed if self.days_observed else 0.0

    @property
    def units_per_day(self) -> float:
        return self.net_units / self.days_observed if self.days_observed else 0.0

    def as_evidence(self) -> dict[str, Any]:
        return {
            "price": self.price,
            "days_observed": self.days_observed,
            "net_units": self.net_units,
            "royalty": round(self.royalty, 2),
            "royalty_per_day": round(self.royalty_per_day, 4),
            "units_per_day": round(self.units_per_day, 4),
        }


def _to_uuid(value: Any) -> UUID | None:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _num(value: Any, default: float | None = None) -> float | None:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


async def _current_price(db: AsyncSession, org_id: UUID, book_id: UUID, records: list[RoyaltyRecord]) -> float | None:
    """Latest recorded price change for the book, else the latest royalty list price."""
    row = (
        await db.execute(
            select(PriceChangeHistory)
            .where(
                PriceChangeHistory.org_id == org_id,
                PriceChangeHistory.book_id == book_id,
                PriceChangeHistory.deleted_at.is_(None),
            )
            .order_by(PriceChangeHistory.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is not None and row.new_price is not None:
        return round(float(row.new_price), 2)
    priced = [r for r in records if r.list_price and Decimal(r.list_price) > 0]
    if priced:
        latest = max(priced, key=lambda r: _as_utc(r.period_end))
        return round(float(latest.list_price), 2)
    return None


async def _royalty_records(db: AsyncSession, org_id: UUID, book_id: UUID, lookback_days: int) -> list[RoyaltyRecord]:
    since = datetime.now(UTC) - timedelta(days=lookback_days)
    result = await db.execute(
        select(RoyaltyRecord).where(
            RoyaltyRecord.org_id == org_id,
            RoyaltyRecord.book_id == book_id,
            RoyaltyRecord.deleted_at.is_(None),
            RoyaltyRecord.period_end >= since,
        )
    )
    return list(result.scalars().all())


def _price_points(records: list[RoyaltyRecord]) -> list[_PricePoint]:
    points: dict[float, _PricePoint] = {}
    seen_rows: set[tuple[Any, ...]] = set()
    for r in records:
        price = round(float(r.list_price or 0), 2)
        if price <= 0:
            continue
        start, end = _as_utc(r.period_start), _as_utc(r.period_end)
        row_key = (r.platform, r.marketplace, r.format_type, start, end, price)
        if row_key in seen_rows:  # the same period imported twice
            continue
        seen_rows.add(row_key)
        point = points.setdefault(price, _PricePoint(price=price))
        point.net_units += int(r.net_units or 0)
        royalty = float(r.net_revenue or 0) or float(r.royalty or 0)
        point.royalty += royalty
        period_key = (start, end)
        if period_key not in point.periods:
            point.periods.add(period_key)
            point.days_observed += max(1, (end - start).days)
    return sorted(points.values(), key=lambda p: p.price)


def _clamp(price: float, config: dict[str, Any]) -> tuple[float, str | None]:
    lo = _num(config.get("min_price"))
    hi = _num(config.get("max_price"))
    if lo is not None and price < lo:
        return round(lo, 2), f"raised to the strategy minimum ${lo:.2f}"
    if hi is not None and price > hi:
        return round(hi, 2), f"lowered to the strategy maximum ${hi:.2f}"
    return round(price, 2), None


def _result(
    book_id: Any,
    strategy_type: str,
    *,
    current_price: float | None,
    recommended_price: float | None,
    data_state: str,
    reason: str,
    evidence: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "book_id": str(book_id),
        "strategy_type": strategy_type,
        "current_price": current_price,
        "recommended_price": recommended_price,
        "data_state": data_state,
        "method": METHODS.get(strategy_type, "Unknown strategy type; no method."),
        "reason": reason,
        "evidence": evidence or [],
    }


async def recommend_price(
    db: AsyncSession,
    org_id: UUID,
    book_id: Any,
    strategy_type: str,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Recommend a price for one book under one strategy (see module docstring)."""
    config = config or {}
    book_uuid = _to_uuid(book_id)
    if book_uuid is None:
        return _result(
            book_id,
            strategy_type,
            current_price=None,
            recommended_price=None,
            data_state="invalid_book_id",
            reason="The strategy names a book id that is not a valid id.",
        )

    if strategy_type == "promotional":
        return _result(
            book_uuid,
            strategy_type,
            current_price=None,
            recommended_price=None,
            data_state="not_applicable",
            reason="Promotional strategies schedule time-boxed prices; there is no standing price to recommend.",
        )
    if strategy_type not in METHODS:
        return _result(
            book_uuid,
            strategy_type,
            current_price=None,
            recommended_price=None,
            data_state="not_applicable",
            reason=f"Strategy type '{strategy_type}' has no recommendation method.",
        )

    lookback = int(_num(config.get("lookback_days"), DEFAULT_LOOKBACK_DAYS) or DEFAULT_LOOKBACK_DAYS)
    records = await _royalty_records(db, org_id, book_uuid, lookback)
    current = await _current_price(db, org_id, book_uuid, records)

    if strategy_type == "competitive_match":
        return await _competitive(db, org_id, book_uuid, config, current)

    min_days = int(_num(config.get("min_days_per_price"), DEFAULT_MIN_DAYS_PER_PRICE) or DEFAULT_MIN_DAYS_PER_PRICE)
    points = _price_points(records)
    evidence = [p.as_evidence() for p in points]
    usable = [p for p in points if p.days_observed >= min_days]
    if len(usable) < MIN_PRICE_POINTS:
        if not points:
            why = f"No royalty records with a list price for this book in the last {lookback} days."
        else:
            why = (
                f"Need sales at {MIN_PRICE_POINTS} or more price points with at least {min_days} days each "
                f"in the last {lookback} days; found {len(usable)} of {len(points)} price point(s) with enough days."
            )
        return _result(
            book_uuid,
            strategy_type,
            current_price=current,
            recommended_price=None,
            data_state="insufficient_data",
            reason=why,
            evidence=evidence,
        )

    if strategy_type == "penetration":
        best = max(usable, key=lambda p: (p.units_per_day, -p.price))
        basis = f"{best.units_per_day:.2f} net units/day at ${best.price:.2f}"
    else:
        best = max(usable, key=lambda p: (p.royalty_per_day, -p.price))
        basis = f"${best.royalty_per_day:.2f} royalty/day at ${best.price:.2f}"

    price, clamp_note = _clamp(best.price, config)
    reason = f"Best observed: {basis}, across {len(usable)} price points."
    if clamp_note:
        reason += f" Recommendation {clamp_note}."
    return _result(
        book_uuid,
        strategy_type,
        current_price=current,
        recommended_price=price,
        data_state="ok",
        reason=reason,
        evidence=evidence,
    )


async def _competitive(
    db: AsyncSession,
    org_id: UUID,
    book_id: UUID,
    config: dict[str, Any],
    current: float | None,
) -> dict[str, Any]:
    rows = (
        (
            await db.execute(
                select(CompetitorPrice)
                .where(
                    CompetitorPrice.org_id == org_id,
                    CompetitorPrice.book_id == book_id,
                    CompetitorPrice.deleted_at.is_(None),
                )
                .order_by(CompetitorPrice.snapshot_date.desc())
            )
        )
        .scalars()
        .all()
    )
    latest: dict[str, float] = {}
    for row in rows:  # newest first: the first price seen per competitor wins
        key = row.competitor_asin or row.competitor_title
        if key not in latest and row.price and row.price > 0:
            latest[key] = float(row.price)
    evidence = [{"competitor": k, "price": v} for k, v in sorted(latest.items())]
    if len(latest) < MIN_COMPETITOR_PRICES:
        return _result(
            book_id,
            "competitive_match",
            current_price=current,
            recommended_price=None,
            data_state="insufficient_data",
            reason=f"Need at least {MIN_COMPETITOR_PRICES} tracked competitor prices for this book; found {len(latest)}.",
            evidence=evidence,
        )
    prices = list(latest.values())
    position = str(config.get("competitive_position") or "median")
    mean = statistics.mean(prices)
    if position == "match_lowest":
        target, basis = min(prices), f"lowest of {len(prices)} competitor prices"
    elif position == "at_average":
        target, basis = mean, f"average of {len(prices)} competitor prices"
    elif position == "below_average":
        offset = _num(config.get("below_average_amount"), 0.0) or 0.0
        target, basis = mean - offset, f"average of {len(prices)} competitor prices less ${offset:.2f}"
    elif position == "premium":
        offset = _num(config.get("premium_amount"), 0.0) or 0.0
        target, basis = mean + offset, f"average of {len(prices)} competitor prices plus ${offset:.2f}"
    else:
        target, basis = statistics.median(prices), f"median of {len(prices)} competitor prices"
    price, clamp_note = _clamp(max(0.0, target), config)
    reason = f"Recommended price is the {basis} (${target:.2f})."
    if clamp_note:
        reason += f" Recommendation {clamp_note}."
    return _result(
        book_id,
        "competitive_match",
        current_price=current,
        recommended_price=price,
        data_state="ok",
        reason=reason,
        evidence=evidence,
    )
