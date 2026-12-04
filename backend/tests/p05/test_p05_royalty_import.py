"""P-05 T-018/T-019: the one royalty importer -- fixtures, natural key, idempotency.

Fails on main: main has two parsers (royalty_importer.py, csv_queue.py) that
insert a new row per CSV row on every import (importing twice doubles every
total), no ``natural_key`` column, KENP rows filed as ebooks, the PR #27
column layouts (``Reporting Month``, ``Net Qty``, ``Sale Date``/``Book``/
``Earnings``) unparsed, and rows without a period dated "this month".
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.models.platform import PlatformAuditLog, PlatformEvent
from app.modules.analytics.models import RoyaltyRecord
from app.modules.analytics.royalty_importer import (
    RoyaltyImportError,
    detect_platform,
    import_royalties,
    natural_key,
    parse_royalty_csv,
)
from app.modules.analytics.schemas import Platform

pytestmark = pytest.mark.usefixtures("tenant_bypass")


async def _rows(db, org_id):
    return list(
        (
            await db.execute(
                select(RoyaltyRecord)
                .where(RoyaltyRecord.org_id == org_id)
                .order_by(RoyaltyRecord.period_start, RoyaltyRecord.format_type, RoyaltyRecord.marketplace)
            )
        ).scalars()
    )


async def _total(db, org_id) -> Decimal:
    value = (
        await db.execute(
            select(func.coalesce(func.sum(RoyaltyRecord.net_revenue), 0)).where(RoyaltyRecord.org_id == org_id)
        )
    ).scalar_one()
    return Decimal(str(value)).quantize(Decimal("0.01"))


# ---------------------------------------------------------------------------
# The three distributor fixtures (recovered from PR #27)
# ---------------------------------------------------------------------------


async def test_kdp_fixture_imports_every_row_with_formats(db_session, org_a, kdp_csv):
    result = await import_royalties(db_session, org_a.org_id, "kdp", kdp_csv)

    assert result.errors == []
    assert result.rows_read == 10
    assert result.records_created == 10
    rows = await _rows(db_session, org_a.org_id)
    assert len(rows) == 10
    assert await _total(db_session, org_a.org_id) == Decimal("6863.20")
    by_format: dict[str, Decimal] = {}
    for r in rows:
        by_format[r.format_type] = by_format.get(r.format_type, Decimal("0")) + Decimal(str(r.net_revenue))
    assert by_format == {
        "ebook": Decimal("3541.45"),
        "paperback": Decimal("1236.25"),
        "hardcover": Decimal("45.50"),
        "kenp": Decimal("2040.00"),
    }
    jan_ebook = next(r for r in rows if r.format_type == "ebook" and r.period_start.month == 1)
    assert jan_ebook.asin == "B0ABC12345"
    assert jan_ebook.units_sold == 145
    assert Decimal(str(jan_ebook.net_revenue)) == Decimal("1020.15")
    assert Decimal(str(jan_ebook.royalty_rate)) == Decimal("0.7000")
    assert jan_ebook.marketplace == "Amazon.com"
    assert jan_ebook.currency == "USD"
    assert jan_ebook.natural_key and len(jan_ebook.natural_key) == 64


async def test_ingram_fixture_imports_net_qty_and_channels(db_session, org_a, ingram_csv):
    result = await import_royalties(db_session, org_a.org_id, "ingram_spark", ingram_csv)

    assert result.errors == []
    rows = await _rows(db_session, org_a.org_id)
    assert len(rows) == 4
    assert await _total(db_session, org_a.org_id) == Decimal("736.00")
    assert {r.marketplace for r in rows} == {"Expanded Distribution", "Wholesale"}
    march = next(r for r in rows if r.period_start.month == 3 and r.marketplace == "Expanded Distribution")
    assert march.isbn == "9781234567890"
    assert march.net_units == 39
    assert march.platform == "ingram_spark"


async def test_d2d_fixture_imports_retailers(db_session, org_a, d2d_csv):
    result = await import_royalties(db_session, org_a.org_id, "draft2digital", d2d_csv)

    assert result.errors == []
    rows = await _rows(db_session, org_a.org_id)
    assert len(rows) == 5
    assert await _total(db_session, org_a.org_id) == Decimal("179.22")
    assert {r.marketplace for r in rows} == {"Apple Books", "Kobo", "Barnes & Noble"}
    assert all(r.title == "Keto Cookbook Secrets" and r.isbn is None for r in rows)


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [("kdp_csv", Platform.KDP), ("ingram_csv", Platform.INGRAM_SPARK), ("d2d_csv", Platform.DRAFT2DIGITAL)],
)
def test_platform_is_detected_from_the_header(fixture, expected, request):
    assert detect_platform(request.getfixturevalue(fixture)) == expected


async def test_auto_platform_imports_and_unknown_header_is_refused(db_session, org_a, d2d_csv):
    result = await import_royalties(db_session, org_a.org_id, "auto", d2d_csv)
    assert result.platform == "draft2digital"
    assert result.records_created == 5

    with pytest.raises(RoyaltyImportError, match="recognise"):
        await import_royalties(db_session, org_a.org_id, "auto", "Foo,Bar\n1,2\n")


# ---------------------------------------------------------------------------
# Idempotency
# ---------------------------------------------------------------------------


async def test_importing_the_same_reports_twice_changes_nothing(db_session, org_a, kdp_csv, ingram_csv, d2d_csv):
    for platform, text in (("kdp", kdp_csv), ("ingram_spark", ingram_csv), ("draft2digital", d2d_csv)):
        await import_royalties(db_session, org_a.org_id, platform, text)
    await db_session.commit()
    first_rows = {
        (r.id, r.natural_key, str(r.net_revenue), r.updated_at) for r in await _rows(db_session, org_a.org_id)
    }
    first_total = await _total(db_session, org_a.org_id)
    assert first_total == Decimal("7778.42")

    for platform, text, count in (("kdp", kdp_csv, 10), ("ingram_spark", ingram_csv, 4), ("draft2digital", d2d_csv, 5)):
        again = await import_royalties(db_session, org_a.org_id, platform, text)
        assert again.records_created == 0
        assert again.records_updated == 0
        assert again.records_imported == 0
        assert again.records_unchanged == count
    await db_session.commit()

    assert await _total(db_session, org_a.org_id) == first_total
    second_rows = {
        (r.id, r.natural_key, str(r.net_revenue), r.updated_at) for r in await _rows(db_session, org_a.org_id)
    }
    assert second_rows == first_rows  # same rows, same ids, not even touched


async def test_corrected_report_updates_in_place(db_session, org_a):
    original = "Royalty Date,ASIN,Title,Transaction Type,Units Sold,Royalty,Currency\n2026-01,B0X,Book,Kindle eBook,10,70.00,USD\n"
    corrected = original.replace("10,70.00", "12,84.00")

    await import_royalties(db_session, org_a.org_id, "kdp", original)
    result = await import_royalties(db_session, org_a.org_id, "kdp", corrected)

    assert (result.records_created, result.records_updated) == (0, 1)
    rows = await _rows(db_session, org_a.org_id)
    assert len(rows) == 1
    assert rows[0].units_sold == 12
    assert Decimal(str(rows[0].net_revenue)) == Decimal("84.00")


async def test_rows_sharing_a_key_in_one_file_are_summed(db_session, org_a):
    # KDP lists Standard and Countdown sales of one book separately; IngramSpark
    # lists sales and returns separately. One record each, summed.
    kdp = (
        "Royalty Date,ASIN,Title,Marketplace,Transaction Type,Units Sold,Units Refunded,Royalty,Currency\n"
        "2026-01,B0X,Book,Amazon.com,Standard,10,0,70.00,USD\n"
        "2026-01,B0X,Book,Amazon.com,Kindle Countdown Deals,5,1,10.00,USD\n"
        "2026-01,B0X,Book,Amazon.co.uk,Standard,3,0,6.00,GBP\n"
    )
    result = await import_royalties(db_session, org_a.org_id, "kdp", kdp)

    assert result.rows_read == 3
    assert result.records_created == 2
    rows = await _rows(db_session, org_a.org_id)
    us = next(r for r in rows if r.currency == "USD")
    assert (us.units_sold, us.units_refunded, us.net_units) == (15, 1, 14)
    assert Decimal(str(us.net_revenue)) == Decimal("80.00")
    assert len(us.raw_data["rows"]) == 2

    again = await import_royalties(db_session, org_a.org_id, "kdp", kdp)
    assert again.records_unchanged == 2 and again.records_imported == 0


async def test_natural_key_components():
    base = {
        "platform": "kdp",
        "asin": "b0x",
        "isbn": None,
        "title": "Book",
        "marketplace": "Amazon.com",
        "format_type": "ebook",
        "period_start": __import__("datetime").date(2026, 1, 1),
        "currency": "usd",
    }
    key = natural_key(base)
    assert key == natural_key({**base, "asin": "B0X", "marketplace": " amazon.com ", "currency": "USD"})
    assert key == natural_key({**base, "title": "A Different Title"})  # ASIN wins over title
    for change in (
        {"platform": "draft2digital"},
        {"asin": "B0Y"},
        {"isbn": "978-1-23"},
        {"marketplace": "Amazon.co.uk"},
        {"format_type": "kenp"},
        {"period_start": __import__("datetime").date(2026, 2, 1)},
        {"currency": "GBP"},
    ):
        assert natural_key({**base, **change}) != key, change


async def test_the_same_report_in_another_org_is_that_orgs_own(db_session, org_a, org_b, kdp_csv):
    await import_royalties(db_session, org_a.org_id, "kdp", kdp_csv)
    other = await import_royalties(db_session, org_b.org_id, "kdp", kdp_csv)

    assert other.records_created == 10  # not "unchanged": the key is unique per org only
    assert len(await _rows(db_session, org_a.org_id)) == 10
    assert len(await _rows(db_session, org_b.org_id)) == 10


# ---------------------------------------------------------------------------
# Parsing edge cases (ported from the deleted csv_queue tests)
# ---------------------------------------------------------------------------


def test_rows_without_title_or_period_are_reported_not_invented():
    text = (
        "Royalty Date,ASIN,Title,Units Sold,Royalty,Currency\n"
        "2026-01,B0X,,10,1.00,USD\n"
        ",B0Y,No Period,10,1.00,USD\n"
        "someday,B0Z,Bad Period,10,1.00,USD\n"
        "2026-01,B0W,Good,10,1.00,USD\n"
        ",,,,,\n"
    )
    parsed = parse_royalty_csv(Platform.KDP, text)
    assert [r["title"] for r in parsed.records] == ["Good"]
    assert parsed.rows_read == 4  # the blank line is not a row
    assert len(parsed.errors) == 3
    assert "missing title" in parsed.errors[0]
    assert "reporting period" in parsed.errors[1] and "reporting period" in parsed.errors[2]


def test_money_formats_and_unicode_titles():
    text = (
        "Royalty Date,ASIN,Title,Units Sold,Royalty,Currency\n"
        '2026-01,B0A,Café — Ñandú,"1,200","$1,020.15",USD\n'
        "2026-01,B0B,Refund,0,(3.50),USD\n"
        "2026-01,B0C,Euro,1,€2.00,EUR\n"
    )
    records = {r["title"]: r for r in parse_royalty_csv(Platform.KDP, text).records}
    assert records["Café — Ñandú"]["units_sold"] == 1200
    assert records["Café — Ñandú"]["net_revenue"] == Decimal("1020.15")
    assert records["Refund"]["net_revenue"] == Decimal("-3.50")
    assert records["Euro"]["net_revenue"] == Decimal("2.00")
    assert records["Euro"]["currency"] == "EUR"


def test_legacy_column_layouts_still_parse():
    kdp = (
        "Title,ASIN,Marketplace,Royalty Type,Units Sold,Units Refunded,Net Units Sold,Avg List Price,Currency,Royalty,Royalty Date\n"
        "My Book,B012345678,Amazon.com,Kindle Edition,100,5,95,9.99,USD,6.99,January 2024\n"
    )
    ingram = (
        "Title,ISBN,Format,Quantity,Publisher Compensation,Currency Code,Sale/Return,Reporting Date\n"
        "Print,978-1-234-56789-0,Paperback,3,9.00,USD,Return,2024-01-15\n"
    )
    d2d = "Title,ISBN,Channel,Payout,Currency,Period,Units\neBook,9781234567890,Kobo,15.00,USD,Jan 2024,10\n"
    k = parse_royalty_csv(Platform.KDP, kdp).records[0]
    assert (k["net_units"], k["gross_revenue"], k["format_type"]) == (95, Decimal("949.05"), "ebook")
    i = parse_royalty_csv(Platform.INGRAM_SPARK, ingram).records[0]
    assert (i["units_refunded"], i["net_units"], i["isbn"]) == (3, -3, "9781234567890")
    assert i["period_end"].day == 16  # a dated row covers that day
    d = parse_royalty_csv(Platform.DRAFT2DIGITAL, d2d).records[0]
    assert (d["marketplace"], d["net_units"], d["period_end"].month) == ("Kobo", 10, 2)


async def test_oversized_upload_is_refused(db_session, org_a):
    from app.modules.analytics import royalty_importer

    big = "x" * (royalty_importer.MAX_IMPORT_BYTES + 1)
    with pytest.raises(RoyaltyImportError, match="larger than"):
        await import_royalties(db_session, org_a.org_id, "kdp", big.encode())


# ---------------------------------------------------------------------------
# Audit + event
# ---------------------------------------------------------------------------


async def test_import_records_audit_and_emits_event(db_session, org_a, ingram_csv):
    result = await import_royalties(
        db_session, org_a.org_id, "ingram_spark", ingram_csv, actor_user_id=org_a.user_id, file_name="ingram.csv"
    )

    audit = (
        await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "royalties.import"))
    ).scalar_one()
    assert audit.org_id == org_a.org_id
    assert audit.actor_user_id == org_a.user_id
    assert audit.target_id == str(result.import_batch_id)
    assert audit.metadata_["records_created"] == 4
    assert audit.metadata_["file_name"] == "ingram.csv"

    event = (
        await db_session.execute(select(PlatformEvent).where(PlatformEvent.event_type == "royalties.import.completed"))
    ).scalar_one()
    assert event.org_id == org_a.org_id
    assert event.payload["platform"] == "ingram_spark"
    assert event.payload["records_created"] == 4
    assert event.payload["import_batch_id"] == str(result.import_batch_id)


async def test_imported_rows_link_to_the_orgs_catalogue(db_session, org_a, org_b, make_book, kdp_csv, ingram_csv):
    mine = await make_book(org_a.org_id, title="Keto Cookbook Secrets", isbn="978-1234567890", asin="B0ABC12345")
    await make_book(org_b.org_id, title="Keto Cookbook Secrets", isbn="9781234567890", asin="B0ABC12345")

    await import_royalties(db_session, org_a.org_id, "kdp", kdp_csv)
    await import_royalties(db_session, org_a.org_id, "ingram_spark", ingram_csv)

    assert {r.book_id for r in await _rows(db_session, org_a.org_id)} == {mine.id}
