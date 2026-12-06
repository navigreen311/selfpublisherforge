"""P-05 T-021: analytics production paths contain no random numbers.

Fails on main: book_performance_service.py answered an empty database with
``random.randint`` BSR history, random review counts and a fixed fake revenue
breakdown -- different "data" on every call, presented as the book's own.
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path

import pytest

import app.modules.analytics as analytics_pkg
import app.tasks.analytics as analytics_tasks

pytestmark = pytest.mark.usefixtures("tenant_bypass")


def _production_files() -> list[Path]:
    root = Path(str(analytics_pkg.__file__)).parent
    return [*sorted(root.rglob("*.py")), Path(str(analytics_tasks.__file__))]


def test_no_random_module_in_analytics():
    offenders = []
    for path in _production_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import) and any(a.name in ("random", "numpy.random") for a in node.names):
                offenders.append(path.name)
            if isinstance(node, ast.ImportFrom) and node.module in ("random", "numpy.random"):
                offenders.append(path.name)
    assert offenders == []


async def test_book_performance_on_empty_db_is_deterministic_and_says_no_data(db_session):
    from app.modules.analytics.book_performance_service import get_book_performance

    org_id, book_id = uuid.uuid4(), uuid.uuid4()
    first = await get_book_performance(db_session, org_id, book_id, period="90d")
    second = await get_book_performance(db_session, org_id, book_id, period="90d")

    assert first == second
    assert first["data_state"] == "no_data"
    assert first["bsr_history"] == [] and first["revenue_breakdown"] == [] and first["review_trend"] == []
    stats = first["stats"]
    assert stats["current_bsr"] is None
    assert stats["monthly_revenue"] is None and stats["total_revenue"] is None and stats["total_units"] is None
    assert "No BSR or sales records" in stats["note"]


async def test_book_performance_with_data_reports_ok(db_session):
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    from app.modules.analytics.book_performance_service import get_book_performance
    from app.modules.analytics.models import BSRTracking, SalesData

    org_id, book_id = uuid.uuid4(), uuid.uuid4()
    db_session.add(
        BSRTracking(org_id=org_id, book_id=book_id, bsr=4242, recorded_at=datetime.now(UTC) - timedelta(days=2))
    )
    db_session.add(
        SalesData(
            org_id=org_id,
            book_id=book_id,
            date=datetime.now(UTC) - timedelta(days=3),
            format="ebook",
            units=30,
            revenue=Decimal("90.00"),
        )
    )
    await db_session.flush()

    result = await get_book_performance(db_session, org_id, book_id, period="30d")

    assert result["data_state"] == "ok"
    assert result["stats"]["current_bsr"] == 4242
    assert result["stats"]["total_units"] == 30
    assert result["stats"]["avg_daily_sales"] == 1.0
    assert result["review_trend"] == []


async def test_book_performance_tolerates_a_bad_period(db_session):
    from app.modules.analytics.book_performance_service import get_book_performance

    result = await get_book_performance(db_session, uuid.uuid4(), uuid.uuid4(), period="lotsd")
    assert result["stats"]["period_days"] == 90
