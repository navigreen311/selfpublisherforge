"""P-10 (roadmap P-25): series read-through analytics.

Fails on main: ``/api/v1/series`` has no routes there (P-00 mounted an empty
router) and ``app.modules.series_analytics.service`` does not exist.

Seeding runs inside explicit ``tenant_bypass`` blocks only, so every request
below goes through the real tenant guard with the caller's own org context.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenant import tenant_bypass

API = "/api/v1/series"
END = dt.date(2026, 11, 30)  # a 90-day window ending here starts on 2026-09-02


def _day(d: dt.date) -> dt.datetime:
    return dt.datetime(d.year, d.month, d.day, 12, tzinfo=dt.UTC)


async def _project(db: AsyncSession, org_id: uuid.UUID):
    from app.models.project import Project, ProjectType

    p = Project(id=uuid.uuid4(), org_id=org_id, title="Series project", type=ProjectType.SERIES)
    db.add(p)
    await db.flush()
    return p


async def _book(db: AsyncSession, project, title: str, page_count: int | None = None):
    from app.models.project import Book

    b = Book(
        id=uuid.uuid4(),
        project_id=project.id,
        title=title,
        metadata_={"kenp_page_count": page_count} if page_count else None,
    )
    db.add(b)
    await db.flush()
    return b


async def _series(db: AsyncSession, org_id: uuid.UUID, name: str = "Moon Garden"):
    from app.modules.specialty.models.shared import BookSeries

    s = BookSeries(id=uuid.uuid4(), org_id=org_id, name=name, book_type="coloring")
    db.add(s)
    await db.flush()
    return s


async def _link(db: AsyncSession, org_id, series, books):
    from app.modules.series_analytics.models import SeriesBookLink

    for pos, b in enumerate(books, start=1):
        db.add(SeriesBookLink(org_id=org_id, book_series_id=series.id, book_id=b.id, position=pos))
    await db.flush()


async def _sale(db: AsyncSession, org_id, book_id, day: dt.date, units: int = 0, kenp: int = 0, fmt: str = "ebook"):
    from app.modules.analytics.models import SalesData

    db.add(
        SalesData(
            id=uuid.uuid4(),
            org_id=org_id,
            book_id=book_id,
            date=_day(day),
            marketplace="US",
            format=fmt,
            units=units,
            kenp_read=kenp,
            revenue=Decimal("0"),
            royalties=Decimal("0"),
        )
    )
    await db.flush()


async def _three_book_series(db: AsyncSession, org_id: uuid.UUID):
    """Book titles sort Z, A, M so that title order != series order."""
    project = await _project(db, org_id)
    b1 = await _book(db, project, "Zinnia (Book 1)", page_count=300)
    b2 = await _book(db, project, "Aster (Book 2)", page_count=300)
    b3 = await _book(db, project, "Marigold (Book 3)")
    series = await _series(db, org_id)
    await _link(db, org_id, series, [b1, b2, b3])
    return series, b1, b2, b3


async def _read(client: AsyncClient, tenant, series_id, **params):
    q = {"end": END.isoformat(), "window_days": 90, "windows": 1} | params
    return await client.get(f"{API}/{series_id}/read-through", params=q, headers=tenant.headers)


# ---------------------------------------------------------------------------
# Read-through math
# ---------------------------------------------------------------------------


async def test_read_through_math_on_three_book_series(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    with tenant_bypass("test seed"):
        series, b1, b2, b3 = await _three_book_series(db_session, org_a.org_id)
        # Book 1: 60 + 40 units, 3000 KENP pages / 300 = 10 reads -> 110 readers.
        await _sale(db_session, org_a.org_id, b1.id, dt.date(2026, 10, 1), units=60, kenp=1000)
        await _sale(db_session, org_a.org_id, b1.id, dt.date(2026, 11, 30), units=40, kenp=2000)
        # Book 2: 50 units + 1500/300 = 5 reads -> 55 readers.
        await _sale(db_session, org_a.org_id, b2.id, dt.date(2026, 10, 2), units=50, kenp=1500)
        # Book 3: 30 units, no KENP (no page count needed).
        await _sale(db_session, org_a.org_id, b3.id, dt.date(2026, 10, 3), units=30)
        # Outside the window: must not count.
        await _sale(db_session, org_a.org_id, b1.id, dt.date(2026, 9, 1), units=999)
        await _sale(db_session, org_a.org_id, b2.id, dt.date(2026, 12, 1), units=999)
        # Another org's rows against the same book id: must not count.
        await _sale(db_session, org_b.org_id, b1.id, dt.date(2026, 10, 1), units=5000)
        await db_session.commit()

    r = await _read(client, org_a, series.id)
    assert r.status_code == 200, r.text
    body = r.json()

    assert body["method"]["minimum_book_one_readers"] == 10
    assert "readers(N) / readers(1)" in body["method"]["read_through_from_book_one"]
    assert "KENP page count" in body["method"]["readers"]
    assert body["state"] == "ok"
    latest = body["latest"]
    assert latest["start"] == "2026-09-02" and latest["end"] == "2026-11-30"
    assert latest["data_source"] == "sales_data"
    assert latest["book_one_readers"] == 110.0

    steps = latest["steps"]
    assert [s["book_id"] for s in steps] == [str(b1.id), str(b2.id), str(b3.id)]
    assert [s["position"] for s in steps] == [1, 2, 3]
    assert [s["units"] for s in steps] == [100, 50, 30]
    assert [s["kenp_pages_read"] for s in steps] == [3000, 1500, 0]
    assert [s["readers"] for s in steps] == [110.0, 55.0, 30.0]
    assert [s["read_through_from_book_one"] for s in steps] == [1.0, 0.5, round(30 / 110, 4)]
    assert [s["read_through_from_previous"] for s in steps] == [None, 0.5, round(30 / 55, 4)]
    assert all(s["state"] == "ok" for s in steps)
    assert latest["series_read_through"] == round(30 / 110, 4)


async def test_series_order_comes_from_links_not_titles_or_creation(
    client: AsyncClient, db_session: AsyncSession, org_a
):
    with tenant_bypass("test seed"):
        series, b1, b2, b3 = await _three_book_series(db_session, org_a.org_id)
        await _sale(db_session, org_a.org_id, b1.id, dt.date(2026, 10, 1), units=20)
        await _sale(db_session, org_a.org_id, b2.id, dt.date(2026, 10, 1), units=40)
        await _sale(db_session, org_a.org_id, b3.id, dt.date(2026, 10, 1), units=10)
        await db_session.commit()

    # Reorder: book 3 becomes book 1.
    r = await client.put(
        f"{API}/{series.id}/books", json={"book_ids": [str(b3.id), str(b1.id), str(b2.id)]}, headers=org_a.headers
    )
    assert r.status_code == 200, r.text
    assert [b["book_id"] for b in r.json()["books"]] == [str(b3.id), str(b1.id), str(b2.id)]

    r = await client.get(f"{API}/{series.id}/books", headers=org_a.headers)
    assert [(b["position"], b["book_id"]) for b in r.json()["books"]] == [
        (1, str(b3.id)),
        (2, str(b1.id)),
        (3, str(b2.id)),
    ]

    latest = (await _read(client, org_a, series.id)).json()["latest"]
    assert latest["book_one_readers"] == 10.0
    assert [s["read_through_from_book_one"] for s in latest["steps"]] == [1.0, 2.0, 4.0]  # not capped at 1
    assert [s["read_through_from_previous"] for s in latest["steps"]] == [None, 2.0, 2.0]


async def test_royalty_records_used_only_when_no_sales_data(client: AsyncClient, db_session: AsyncSession, org_a):
    from app.modules.analytics.models import RoyaltyRecord

    with tenant_bypass("test seed"):
        series, b1, b2, _b3 = await _three_book_series(db_session, org_a.org_id)
        for book, units in ((b1, 40), (b2, 10)):
            db_session.add(
                RoyaltyRecord(
                    id=uuid.uuid4(),
                    org_id=org_a.org_id,
                    book_id=book.id,
                    platform="kdp",
                    title=book.title,
                    net_units=units,
                    period_start=_day(dt.date(2026, 10, 1)),
                    period_end=_day(dt.date(2026, 10, 31)),
                )
            )
        await db_session.commit()

    latest = (await _read(client, org_a, series.id)).json()["latest"]
    assert latest["data_source"] == "royalty_records"
    assert [s["read_through_from_book_one"] for s in latest["steps"]] == [1.0, 0.25, 0.0]

    # Once any sales_data exists in the window, royalty rows are not added on top.
    with tenant_bypass("test seed"):
        await _sale(db_session, org_a.org_id, b1.id, dt.date(2026, 10, 5), units=20)
        await _sale(db_session, org_a.org_id, b2.id, dt.date(2026, 10, 5), units=5)
        await db_session.commit()
    latest = (await _read(client, org_a, series.id)).json()["latest"]
    assert latest["data_source"] == "sales_data"
    assert [s["units"] for s in latest["steps"]] == [20, 5, 0]


async def test_trend_over_consecutive_windows(client: AsyncClient, db_session: AsyncSession, org_a):
    with tenant_bypass("test seed"):
        series, b1, b2, b3 = await _three_book_series(db_session, org_a.org_id)
        # Older window (2026-06-04 .. 2026-09-01): 100 -> 80 -> 40
        await _sale(db_session, org_a.org_id, b1.id, dt.date(2026, 7, 1), units=100)
        await _sale(db_session, org_a.org_id, b2.id, dt.date(2026, 7, 1), units=80)
        await _sale(db_session, org_a.org_id, b3.id, dt.date(2026, 7, 1), units=40)
        await db_session.commit()

    body = (await _read(client, org_a, series.id, windows=2)).json()
    older, latest = body["trend"]
    assert (older["start"], older["end"]) == ("2026-06-04", "2026-09-01")
    assert older["state"] == "ok" and older["series_read_through"] == 0.4
    assert latest == body["latest"]
    assert latest["state"] == "insufficient_data" and latest["reason"] == "no_sales_data"
    assert latest["series_read_through"] is None
    assert body["state"] == "insufficient_data"


# ---------------------------------------------------------------------------
# Insufficient data: an explicit state, never a number
# ---------------------------------------------------------------------------


async def test_insufficient_data_states(client: AsyncClient, db_session: AsyncSession, org_a):
    with tenant_bypass("test seed"):
        project = await _project(db_session, org_a.org_id)
        lone = await _book(db_session, project, "Lone")
        single = await _series(db_session, org_a.org_id, "Single")
        await _link(db_session, org_a.org_id, single, [lone])
        await _sale(db_session, org_a.org_id, lone.id, dt.date(2026, 10, 1), units=500)

        small, s1, s2, _s3 = await _three_book_series(db_session, org_a.org_id)
        await _sale(db_session, org_a.org_id, s1.id, dt.date(2026, 10, 1), units=9)  # below minimum of 10
        await _sale(db_session, org_a.org_id, s2.id, dt.date(2026, 10, 1), units=9)

        empty = await _series(db_session, org_a.org_id, "Empty")
        await db_session.commit()

    for series_id, reason in ((single.id, "fewer_than_two_books"), (small.id, "book_one_below_minimum")):
        body = (await _read(client, org_a, series_id)).json()
        assert body["state"] == "insufficient_data"
        assert body["reason"] == reason
        assert body["latest"]["series_read_through"] is None
        assert all(s["read_through_from_book_one"] is None for s in body["latest"]["steps"])
        assert all(s["state"] == "insufficient_data" for s in body["latest"]["steps"])

    body = (await _read(client, org_a, empty.id)).json()
    assert body["reason"] == "fewer_than_two_books" and body["books"] == [] and body["latest"]["steps"] == []


async def test_kenp_without_page_count_is_unknown_not_zero(client: AsyncClient, db_session: AsyncSession, org_a):
    with tenant_bypass("test seed"):
        series, b1, b2, b3 = await _three_book_series(db_session, org_a.org_id)  # b3 has no page count
        await _sale(db_session, org_a.org_id, b1.id, dt.date(2026, 10, 1), units=100)
        await _sale(db_session, org_a.org_id, b2.id, dt.date(2026, 10, 1), units=50)
        await _sale(db_session, org_a.org_id, b3.id, dt.date(2026, 10, 1), units=10, kenp=900)
        await db_session.commit()

    latest = (await _read(client, org_a, series.id)).json()["latest"]
    assert latest["state"] == "ok"
    step3 = latest["steps"][2]
    assert step3["readers"] is None
    assert step3["read_through_from_book_one"] is None
    assert step3["state"] == "insufficient_data" and step3["reason"] == "kenp_page_count_unknown"
    assert latest["series_read_through"] is None
    assert latest["steps"][1]["read_through_from_book_one"] == 0.5


async def test_book_one_kenp_without_page_count(client: AsyncClient, db_session: AsyncSession, org_a):
    with tenant_bypass("test seed"):
        project = await _project(db_session, org_a.org_id)
        first = await _book(db_session, project, "First")  # no page count
        second = await _book(db_session, project, "Second", page_count=200)
        series = await _series(db_session, org_a.org_id)
        await _link(db_session, org_a.org_id, series, [first, second])
        await _sale(db_session, org_a.org_id, first.id, dt.date(2026, 10, 1), units=50, kenp=400)
        await _sale(db_session, org_a.org_id, second.id, dt.date(2026, 10, 1), units=20)
        await db_session.commit()

    body = (await _read(client, org_a, series.id)).json()
    assert body["reason"] == "book_one_readers_unknown"
    assert body["latest"]["book_one_readers"] is None


# ---------------------------------------------------------------------------
# List + candidate books
# ---------------------------------------------------------------------------


async def test_list_series_headline(client: AsyncClient, db_session: AsyncSession, org_a):
    with tenant_bypass("test seed"):
        series, b1, _b2, b3 = await _three_book_series(db_session, org_a.org_id)
        await _sale(db_session, org_a.org_id, b1.id, dt.date(2026, 11, 1), units=50)
        await _sale(db_session, org_a.org_id, b3.id, dt.date(2026, 11, 1), units=10)
        await _series(db_session, org_a.org_id, "Another")
        await db_session.commit()

    r = await client.get(API, params={"end": END.isoformat()}, headers=org_a.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    items = {i["name"]: i for i in body["items"]}
    assert items["Moon Garden"]["series_read_through"] == 0.2
    assert items["Moon Garden"]["book_count"] == 3 and items["Moon Garden"]["state"] == "ok"
    assert items["Another"]["state"] == "insufficient_data"
    assert items["Another"]["series_read_through"] is None
    assert body["method"]["minimum_book_one_readers"] == 10

    r = await client.get(f"{API}/candidate-books", headers=org_a.headers)
    assert {i["title"] for i in r.json()["items"]} == {"Zinnia (Book 1)", "Aster (Book 2)", "Marigold (Book 3)"}


async def test_set_books_rejects_duplicates(client: AsyncClient, db_session: AsyncSession, org_a):
    with tenant_bypass("test seed"):
        series, b1, _b2, _b3 = await _three_book_series(db_session, org_a.org_id)
        await db_session.commit()
    r = await client.put(f"{API}/{series.id}/books", json={"book_ids": [str(b1.id), str(b1.id)]}, headers=org_a.headers)
    assert r.status_code == 422


async def test_set_books_empty_clears_membership(client: AsyncClient, db_session: AsyncSession, org_a):
    with tenant_bypass("test seed"):
        series, *_ = await _three_book_series(db_session, org_a.org_id)
        await db_session.commit()
    r = await client.put(f"{API}/{series.id}/books", json={"book_ids": []}, headers=org_a.headers)
    assert r.status_code == 200 and r.json()["books"] == []


# ---------------------------------------------------------------------------
# Two orgs
# ---------------------------------------------------------------------------


async def test_org_b_cannot_see_or_change_org_a_series(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    with tenant_bypass("test seed"):
        series, b1, b2, b3 = await _three_book_series(db_session, org_a.org_id)
        await _sale(db_session, org_a.org_id, b1.id, dt.date(2026, 10, 1), units=100)
        b_project = await _project(db_session, org_b.org_id)
        b_book = await _book(db_session, b_project, "Org B book")
        await db_session.commit()

    assert (await _read(client, org_b, series.id)).status_code == 404
    assert (await client.get(f"{API}/{series.id}/books", headers=org_b.headers)).status_code == 404
    r = await client.put(f"{API}/{series.id}/books", json={"book_ids": [str(b_book.id)]}, headers=org_b.headers)
    assert r.status_code == 404

    listing = (await client.get(API, headers=org_b.headers)).json()
    assert listing["items"] == []
    cands = (await client.get(f"{API}/candidate-books", headers=org_b.headers)).json()["items"]
    assert [c["title"] for c in cands] == ["Org B book"]

    # Org A cannot pull org B's book into its series either.
    r = await client.put(
        f"{API}/{series.id}/books", json={"book_ids": [str(b1.id), str(b_book.id)]}, headers=org_a.headers
    )
    assert r.status_code == 422
    assert str(b_book.id) in r.text  # names the id it rejected, says nothing about whose it is
    # ...and the failed write left org A's order intact.
    books = (await client.get(f"{API}/{series.id}/books", headers=org_a.headers)).json()["books"]
    assert [b["book_id"] for b in books] == [str(b1.id), str(b2.id), str(b3.id)]


async def test_viewer_cannot_set_books(client: AsyncClient, db_session: AsyncSession, org_a):
    from app.core.security import create_access_token, hash_password
    from app.models.user import User, UserSession

    with tenant_bypass("test seed"):
        series, b1, *_ = await _three_book_series(db_session, org_a.org_id)
        viewer = User(
            id=uuid.uuid4(),
            org_id=org_a.org_id,
            email="viewer@org-a.test",
            password_hash=hash_password("not-a-real-password"),
            name="Viewer",
            role="viewer",
            is_active=True,
        )
        db_session.add(viewer)
        await db_session.flush()
        login = UserSession(
            id=uuid.uuid4(), user_id=viewer.id, expires_at=dt.datetime.now(dt.UTC) + dt.timedelta(days=1)
        )
        db_session.add(login)
        await db_session.commit()
    token = create_access_token(
        {"sub": str(viewer.id), "org_id": str(org_a.org_id), "role": "viewer", "sid": str(login.id)}
    )
    headers = {"Authorization": f"Bearer {token}"}

    r = await client.put(f"{API}/{series.id}/books", json={"book_ids": [str(b1.id)]}, headers=headers)
    assert r.status_code == 403
    # Reads stay open to every role.
    assert (await client.get(f"{API}/{series.id}/books", headers=headers)).status_code == 200


@pytest.mark.parametrize("params", [{"window_days": 3}, {"window_days": 400}, {"windows": 0}, {"windows": 13}])
async def test_window_parameters_are_bounded(client: AsyncClient, db_session: AsyncSession, org_a, params):
    with tenant_bypass("test seed"):
        series, *_ = await _three_book_series(db_session, org_a.org_id)
        await db_session.commit()
    assert (await _read(client, org_a, series.id, **params)).status_code == 422
