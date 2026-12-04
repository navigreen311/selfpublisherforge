"""P-05 T-022: vendor contract fixtures for the IngramSpark and Draft2Digital clients.

The JSON under tests/fixtures/royalty_imports/vendor_api/ is replayed with
respx at each client's (guessed, labelled) base URL. These fixtures pin the
shape the clients assume -- they are NOT recordings of the vendors, who
publish no such APIs; the clients and fixtures say so.

Fails on main: the D2D client returned ``{title, isbn, units, revenue(float),
channel}`` with no period, so the sync's upsert raised KeyError on every row
and stored nothing; neither client marked its base URL as a guess; the sync
signed requests to an invented KDP reporting API.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import select

from app.modules.analytics import d2d_client, ingram_client
from app.modules.analytics.models import RoyaltyRecord
from app.modules.analytics.royalty_importer import import_normalised_records
from tests.p05.conftest import FIXTURES

VENDOR = FIXTURES / "vendor_api"


def _load(name: str) -> dict:
    return json.loads((VENDOR / name).read_text(encoding="utf-8"))


def test_clients_label_their_contract_as_unverified():
    for module in (ingram_client, d2d_client):
        assert module.API_CONTRACT_STATUS == "unverified"
        assert "GUESSED" in Path(str(module.__file__)).read_text(encoding="utf-8")
        assert "UNVERIFIED CONTRACT" in (module.__doc__ or "")
    for name in ("ingram_compensation_reports.json", "d2d_payouts_reports.json", "d2d_books.json"):
        assert _load(name)["_fixture"].startswith("CONTRACT FIXTURE, NOT A RECORDING")


@respx.mock
async def test_ingram_fixture_parses_into_royalty_rows():
    route = respx.get(f"{ingram_client.DEFAULT_BASE_URL}/compensation/reports").mock(
        return_value=httpx.Response(200, json=_load("ingram_compensation_reports.json"))
    )
    client = ingram_client.IngramSparkClient(api_key="k", api_secret="s")

    records = await client.fetch_royalties(date(2026, 3, 1), date(2026, 3, 31))

    assert route.called
    request = route.calls.last.request
    assert request.url.params["startDate"] == "2026-03-01" and request.url.params["endDate"] == "2026-03-31"
    assert request.headers["X-IngramSpark-Key"] == "k" and request.headers["X-IngramSpark-Signature"]
    assert len(records) == 2  # the malformed third entry is skipped, not guessed
    first, second = records
    assert first["platform"] == "ingram_spark"
    assert (first["title"], first["isbn"], first["format_type"]) == (
        "Keto Cookbook Secrets",
        "9781234567890",
        "paperback",
    )
    assert (first["units_sold"], first["units_refunded"], first["net_units"]) == (39, 1, 38)
    assert first["net_revenue"] == Decimal("280.00") and first["gross_revenue"] == Decimal("584.61")
    assert first["period_start"] == datetime(2026, 3, 1, tzinfo=UTC)
    assert first["period_end"] == datetime(2026, 4, 1, tzinfo=UTC)
    assert (second["currency"], second["marketplace"], second["format_type"]) == ("GBP", "GB", "hardcover")


@respx.mock
async def test_d2d_fixture_parses_into_royalty_rows():
    respx.get(f"{d2d_client.DEFAULT_BASE_URL}/payouts/reports").mock(
        return_value=httpx.Response(200, json=_load("d2d_payouts_reports.json"))
    )
    client = d2d_client.D2DClient(api_key="k")

    records = await client.fetch_royalties(date(2026, 3, 1), date(2026, 3, 31))

    assert len(records) == 2  # "royaltyAmount": "twelve" is skipped
    apple, kobo = records
    assert apple["platform"] == "draft2digital"
    assert (apple["marketplace"], apple["channel"], apple["units_sold"]) == ("Apple Books", "Apple Books", 10)
    assert apple["net_revenue"] == Decimal("55.00")
    assert kobo["net_revenue"] == Decimal("14.20")  # "payout" is accepted as the amount
    assert apple["period_start"] == datetime(2026, 3, 1, tzinfo=UTC)
    assert apple["period_end"] == datetime(2026, 4, 1, tzinfo=UTC)


@respx.mock
async def test_d2d_book_list_fixture():
    respx.get(f"{d2d_client.DEFAULT_BASE_URL}/books").mock(
        return_value=httpx.Response(200, json=_load("d2d_books.json"))
    )
    books = await d2d_client.D2DClient(api_key="k").fetch_book_list()
    assert books == [
        {
            "title": "Keto Cookbook Secrets",
            "isbn": "9781234567891",
            "author": "A. N. Author",
            "format": "ebook",
            "status": "published",
            "channels": ["Apple Books", "Kobo", "Barnes & Noble"],
        }
    ]


@respx.mock
@pytest.mark.usefixtures("tenant_bypass")
async def test_vendor_rows_go_through_the_idempotent_upsert(db_session, org_a):
    respx.get(f"{d2d_client.DEFAULT_BASE_URL}/payouts/reports").mock(
        return_value=httpx.Response(200, json=_load("d2d_payouts_reports.json"))
    )
    respx.get(f"{ingram_client.DEFAULT_BASE_URL}/compensation/reports").mock(
        return_value=httpx.Response(200, json=_load("ingram_compensation_reports.json"))
    )
    d2d_rows = await d2d_client.D2DClient(api_key="k").fetch_royalties(date(2026, 3, 1), date(2026, 3, 31))
    ingram_rows = await ingram_client.IngramSparkClient("k", "s").fetch_royalties(date(2026, 3, 1), date(2026, 3, 31))

    first = await import_normalised_records(db_session, org_a.org_id, "draft2digital", d2d_rows, source="api")
    await import_normalised_records(db_session, org_a.org_id, "ingram_spark", ingram_rows, source="api")
    again = await import_normalised_records(db_session, org_a.org_id, "draft2digital", d2d_rows, source="api")

    assert first.records_created == 2
    assert (again.records_created, again.records_unchanged) == (0, 2)
    rows = (await db_session.execute(select(RoyaltyRecord).where(RoyaltyRecord.org_id == org_a.org_id))).scalars()
    assert sorted(r.platform for r in rows) == ["draft2digital", "draft2digital", "ingram_spark", "ingram_spark"]


async def test_sync_reports_kdp_as_unavailable_and_missing_credentials(monkeypatch):
    from app.tasks.analytics import KDP_API_UNAVAILABLE, _fetch_vendor_royalties

    monkeypatch.delenv("INGRAM_SPARK_API_KEY", raising=False)
    monkeypatch.delenv("D2D_API_KEY", raising=False)

    assert await _fetch_vendor_royalties("kdp") == ("unavailable", [], KDP_API_UNAVAILABLE)
    assert "no public royalty-reporting API" in KDP_API_UNAVAILABLE
    status, records, _ = await _fetch_vendor_royalties("ingramspark")
    assert (status, records) == ("not_configured", [])
    status, records, _ = await _fetch_vendor_royalties("d2d")
    assert (status, records) == ("not_configured", [])
    status, _, _ = await _fetch_vendor_royalties("acx")
    assert status == "unsupported"


@respx.mock
async def test_sync_fetches_last_full_month_from_d2d(monkeypatch):
    from app.tasks.analytics import _fetch_vendor_royalties, _previous_month

    monkeypatch.setenv("D2D_API_KEY", "k")
    monkeypatch.delenv("D2D_API_URL", raising=False)
    route = respx.get(f"{d2d_client.DEFAULT_BASE_URL}/payouts/reports").mock(
        return_value=httpx.Response(200, json=_load("d2d_payouts_reports.json"))
    )

    status, records, _ = await _fetch_vendor_royalties("d2d")

    start, end = _previous_month()
    assert status == "fetched" and len(records) == 2
    params = route.calls.last.request.url.params
    assert params["startDate"] == start.date().isoformat()
    assert date.fromisoformat(params["endDate"]).day == (end.date() - start.date()).days  # last day of that month


def test_tasks_module_has_no_invented_kdp_endpoint():
    import app.tasks.analytics as tasks

    source = Path(str(tasks.__file__)).read_text(encoding="utf-8")
    assert "KDP-HMAC-SHA256" not in source and "KDP_API_BASE_URL" not in source
    assert not hasattr(tasks, "_kdp_sign_request")
    assert not hasattr(tasks, "_fetch_kdp_royalties")
