"""Royalty analysis engine.

Provides per-book royalty breakdown with format-specific rates, units,
revenue, and royalty amounts.  Includes optimization tips based on KDP
pricing tiers ($2.99-$9.99 for 70% royalty) and print cost calculations.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# The analysis used to import ``analytics.models.SalesData``, a model that
# does not exist, so it always fell through to an empty result (and then told
# the author every book was "priced within optimal royalty tiers"). It now
# reads the imported royalty records (analytics, read only).
from app.modules.analytics.models import RoyaltyRecord

# KDP royalty tiers for ebooks
ROYALTY_70_MIN = 2.99
ROYALTY_70_MAX = 9.99


def _ebook_royalty_rate(price: float) -> float:
    """Return the KDP ebook royalty rate for a given price."""
    if ROYALTY_70_MIN <= price <= ROYALTY_70_MAX:
        return 0.70
    return 0.35


def _format_royalty_rate(fmt: str, price: float) -> float:
    """Return the royalty rate based on format and price."""
    fmt_lower = fmt.lower() if fmt else "ebook"
    if fmt_lower == "ebook":
        return _ebook_royalty_rate(price)
    if fmt_lower == "paperback":
        return 0.60  # 60% minus printing cost (simplified)
    if fmt_lower == "hardcover":
        return 0.35
    if fmt_lower == "audiobook":
        return 0.40
    return 0.35


def _generate_optimization_tips(rows: list[dict]) -> list[str]:
    """Generate optimization tips based on current pricing data."""
    tips: list[str] = []

    for row in rows:
        price = row.get("price", 0)
        fmt = row.get("format", "ebook")
        title = row.get("book_title", "Unknown")

        if fmt.lower() == "ebook":
            if price < ROYALTY_70_MIN:
                tips.append(
                    f"'{title}' is priced at ${price:.2f} (35% royalty). "
                    f"Raising to ${ROYALTY_70_MIN:.2f} would qualify for the 70% royalty tier, "
                    f"potentially doubling your per-unit royalty."
                )
            elif price > ROYALTY_70_MAX:
                tips.append(
                    f"'{title}' is priced at ${price:.2f} (35% royalty). "
                    f"Lowering to ${ROYALTY_70_MAX:.2f} or below would qualify for the 70% "
                    f"royalty tier on KDP."
                )
        elif fmt.lower() == "paperback" and price < 7.99:
            tips.append(
                f"'{title}' paperback at ${price:.2f} may have thin margins after "
                f"printing costs. Consider raising to at least $7.99 for better "
                f"profitability."
            )

    if not tips and rows:
        tips.append(
            "Every book with sales in this period is priced inside the KDP 70% ebook royalty band "
            "(or above the paperback floor used here). A/B testing price points can show which earns more."
        )
    if not rows:
        tips.append("No royalty records for this period yet. Import a royalty report to see the breakdown.")

    return tips


async def get_royalty_analysis(db: AsyncSession, org_id: UUID, period: str = "30d") -> dict:
    """Per-book royalty breakdown from the org's imported royalty records.

    Groups royalty records whose period ends inside the window by book and
    format. ``revenue`` is gross revenue, ``royalty`` is the royalty the
    report says was earned, ``royalty_rate`` is royalty / revenue as
    reported, and ``price`` is the latest list price seen. Duplicate imports
    of the same period are counted once. No records gives an empty breakdown
    and says so in the tips.
    """
    period_stripped = period.strip().lower()
    try:
        if period_stripped.endswith("d"):
            days = int(period_stripped[:-1])
        elif period_stripped.endswith("w"):
            days = int(period_stripped[:-1]) * 7
        elif period_stripped.endswith("m"):
            days = int(period_stripped[:-1]) * 30
        else:
            days = 30
    except ValueError:
        days = 30
    cutoff = datetime.now(UTC) - timedelta(days=days)

    result = await db.execute(
        select(RoyaltyRecord)
        .where(RoyaltyRecord.org_id == org_id)
        .where(RoyaltyRecord.period_end >= cutoff)
        .where(RoyaltyRecord.deleted_at.is_(None))
    )
    records = result.scalars().all()

    book_agg: dict[tuple, dict] = {}
    seen: set[tuple] = set()
    for record in records:
        dedupe_key = (
            record.book_id,
            record.title,
            record.platform,
            record.marketplace,
            record.format_type,
            record.period_start,
            record.period_end,
            record.list_price,
        )
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        fmt = record.format_type or "ebook"
        book_key = str(record.book_id) if record.book_id else f"title:{record.title}"
        key = (book_key, fmt)
        agg = book_agg.setdefault(
            key,
            {
                "book_id": str(record.book_id) if record.book_id else "",
                "book_title": record.title,
                "format": fmt,
                "units": 0,
                "revenue": 0.0,
                "royalty": 0.0,
                "price": 0.0,
                "_price_at": None,
            },
        )
        agg["units"] += int(record.net_units or 0)
        agg["revenue"] += float(record.gross_revenue or 0)
        agg["royalty"] += float(record.net_revenue or 0) or float(record.royalty or 0)
        list_price = float(record.list_price or 0)
        if list_price > 0 and (agg["_price_at"] is None or record.period_end > agg["_price_at"]):
            agg["price"] = round(list_price, 2)
            agg["_price_at"] = record.period_end

    rows: list[dict] = []
    total_revenue = 0.0
    total_royalty = 0.0
    total_units = 0
    for agg in book_agg.values():
        rate = round(agg["royalty"] / agg["revenue"], 4) if agg["revenue"] > 0 else 0.0
        rows.append(
            {
                "book_id": agg["book_id"],
                "book_title": agg["book_title"],
                "price": agg["price"],
                "format": agg["format"],
                "royalty_rate": rate,
                "units": agg["units"],
                "revenue": round(agg["revenue"], 2),
                "royalty": round(agg["royalty"], 2),
            }
        )
        total_revenue += agg["revenue"]
        total_royalty += agg["royalty"]
        total_units += agg["units"]
    rows.sort(key=lambda r: (-r["revenue"], r["book_title"], r["format"]))

    effective_rate = round(total_royalty / total_revenue, 4) if total_revenue > 0 else 0.0
    priced = [r for r in rows if r["price"] > 0]
    if rows and not priced:
        tips = ["These royalty records carry no list price (for example page reads), so there are no price tips."]
    else:
        tips = _generate_optimization_tips(priced)

    return {
        "rows": rows,
        "totals": {
            "total_units": total_units,
            "total_revenue": round(total_revenue, 2),
            "total_royalty": round(total_royalty, 2),
        },
        "effective_rate": effective_rate,
        "optimization_tips": tips,
    }
