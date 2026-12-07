"""Book performance service for Analytics module.

Provides detailed per-book analytics: BSR history and revenue by format,
read from ``bsr_tracking`` and ``sales_data``.

Nothing here is invented. When the database holds no rows for the book the
response says so (``data_state = "no_data"``, empty series, null figures)
instead of filling the charts with random numbers, which is what an earlier
version did -- a different "BSR" on every refresh, presented as the book's.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.analytics.models import BSRTracking, SalesData

logger = logging.getLogger(__name__)


async def get_book_performance(
    db: AsyncSession,
    org_id: UUID,
    book_id: UUID,
    period: str = "90d",
) -> dict:
    """Return detailed performance data for a specific book.

    Includes a stats summary, BSR history and revenue breakdown by format.
    ``data_state`` is ``"ok"`` when any row was found and ``"no_data"``
    otherwise. ``review_trend`` is always empty: this endpoint has no review
    source (review data lives in the reviews module).
    """
    raw_days = period[:-1] if period.endswith("d") else ""
    days = min(max(int(raw_days), 1), 3650) if raw_days.isdigit() else 90
    start_date = datetime.now(UTC) - timedelta(days=days)

    # --- BSR History ---
    bsr_history: list[dict] = []
    bsr_stmt = (
        select(BSRTracking)
        .where(
            and_(
                BSRTracking.org_id == org_id,
                BSRTracking.book_id == book_id,
                BSRTracking.recorded_at >= start_date,
            )
        )
        .order_by(BSRTracking.recorded_at.asc())
    )
    bsr_result = await db.execute(bsr_stmt)
    bsr_records = bsr_result.scalars().all()
    bsr_history = [
        {
            "recorded_at": r.recorded_at.isoformat() if r.recorded_at else None,
            "bsr": r.bsr,
            "category_rank": r.category_rank,
            "category_name": r.category_name,
        }
        for r in bsr_records
    ]

    # --- Revenue Breakdown by format ---
    revenue_breakdown: list[dict] = []
    rev_stmt = (
        select(
            SalesData.format,
            func.coalesce(func.sum(SalesData.revenue), 0).label("revenue"),
            func.coalesce(func.sum(SalesData.units), 0).label("units"),
        )
        .where(
            and_(
                SalesData.org_id == org_id,
                SalesData.book_id == book_id,
                SalesData.date >= start_date,
            )
        )
        .group_by(SalesData.format)
    )
    rev_result = await db.execute(rev_stmt)
    for row in rev_result.all():
        revenue_breakdown.append(
            {
                "format": row.format or "Unknown",
                "revenue": float(row.revenue),
                "units": int(row.units),
            }
        )

    # --- Stats summary ---
    has_data = bool(bsr_history or revenue_breakdown)
    latest_bsr = bsr_history[-1]["bsr"] if bsr_history else None
    total_revenue = sum(rb["revenue"] for rb in revenue_breakdown)
    total_units = sum(rb["units"] for rb in revenue_breakdown)

    stats: dict = {
        "current_bsr": latest_bsr,
        "monthly_revenue": round(total_revenue / max(days / 30, 1), 2) if revenue_breakdown else None,
        "avg_daily_sales": round(total_units / max(days, 1), 2) if revenue_breakdown else None,
        "total_revenue": round(total_revenue, 2) if revenue_breakdown else None,
        "total_units": total_units if revenue_breakdown else None,
        "period_days": days,
    }
    if not has_data:
        stats["note"] = "No BSR or sales records for this book in the selected period."

    return {
        "book_id": str(book_id),
        "data_state": "ok" if has_data else "no_data",
        "stats": stats,
        "bsr_history": bsr_history,
        "revenue_breakdown": revenue_breakdown,
        "review_trend": [],
    }
