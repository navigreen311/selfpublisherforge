"""P-05 T-020: /api/v1/forecast -- stated method and window, "not enough data", two orgs.

Fails on main: the forecast router is an empty P-00 skeleton.
"""

from __future__ import annotations

from decimal import Decimal

from app.modules.forecast.service import METHOD, MIN_HISTORY_MONTHS, project
from tests.p05.conftest import kdp_rows

API = "/api/v1/forecast"

# Eight months on an exact line: 100, 110, ..., 170. OLS recovers slope 10.
LINEAR = {f"2025-{m:02d}": f"{90 + 10 * m}.00" for m in range(1, 9)}


async def _import(client, tenant, text, platform="kdp"):
    resp = await client.post(
        "/api/v1/royalties/import", json={"platform": platform, "csv_text": text}, headers=tenant.headers
    )
    assert resp.status_code == 200, resp.text


async def test_portfolio_forecast_states_method_window_and_projects_the_trend(client, org_a):
    await _import(client, org_a, kdp_rows(LINEAR))

    body = (await client.get(f"{API}/portfolio?window_months=12&horizon_months=3", headers=org_a.headers)).json()

    assert body["status"] == "ok"
    assert body["method"] == METHOD == "linear_trend_ols"
    assert "least squares" in body["method_description"]
    assert "12 months" in body["method_description"]
    assert body["input_window"] == {"start": "2025-01", "end": "2025-08", "months": 8}
    assert body["months_of_history"] == 8
    assert body["window_months_requested"] == 12
    assert [p["month"] for p in body["projections"]] == ["2025-09", "2025-10", "2025-11"]
    assert [p["net_revenue"] for p in body["projections"]] == ["180.00", "190.00", "200.00"]
    assert body["projected_total"] == "570.00"
    assert body["trend_per_month"] == "10.00"
    assert body["available_currencies"] == ["USD"]


async def test_window_trims_to_the_trailing_months_and_fills_gaps_with_zero(client, org_a):
    months = {**LINEAR, "2024-01": "999.00"}  # far outside a 6-month window
    del months["2025-04"]  # a gap inside the window
    await _import(client, org_a, kdp_rows(months))

    body = (await client.get(f"{API}/portfolio?window_months=6", headers=org_a.headers)).json()

    assert body["input_window"] == {"start": "2025-03", "end": "2025-08", "months": 6}
    assert [h["month"] for h in body["history"]] == ["2025-03", "2025-04", "2025-05", "2025-06", "2025-07", "2025-08"]
    assert body["history"][1]["net_revenue"] == "0.00"
    assert "999" not in str(body["history"])


async def test_short_history_says_not_enough_data_and_gives_no_number(client, org_a, kdp_csv):
    await _import(client, org_a, kdp_csv)  # three months

    body = (await client.get(f"{API}/portfolio", headers=org_a.headers)).json()

    assert body["status"] == "insufficient_data"
    assert body["projections"] is None
    assert body["projected_total"] is None
    assert body["trend_per_month"] is None
    assert body["months_of_history"] == 3
    assert body["message"].startswith("Not enough data")
    assert str(MIN_HISTORY_MONTHS) in body["message"]
    assert body["input_window"] == {"start": "2026-01", "end": "2026-03", "months": 3}
    assert body["method"] == "linear_trend_ols"  # the basis is stated even when there is no number


async def test_empty_org_and_other_currency(client, org_a):
    body = (await client.get(f"{API}/portfolio", headers=org_a.headers)).json()
    assert body["status"] == "insufficient_data" and body["projections"] is None
    assert body["input_window"] is None and body["history"] == []

    await _import(client, org_a, kdp_rows(LINEAR))
    gbp = (await client.get(f"{API}/portfolio?currency=gbp", headers=org_a.headers)).json()
    assert gbp["currency"] == "GBP"
    assert gbp["status"] == "insufficient_data"
    assert gbp["available_currencies"] == ["USD"]


async def test_per_book_forecasts(client, org_a):
    await _import(client, org_a, kdp_rows(LINEAR, title="Trend Book", asin="B0TREND001"))
    await _import(client, org_a, kdp_rows({"2025-07": "50.00", "2025-08": "60.00"}, title="New Book", asin="B0NEW0001"))

    body = (await client.get(f"{API}/books", headers=org_a.headers)).json()

    assert body["portfolio_window_end"] == "2025-08"
    assert body["method"] == "linear_trend_ols" and body["horizon_months"] == 3
    books = {b["title"]: b for b in body["books"]}
    assert books["Trend Book"]["status"] == "ok"
    assert books["Trend Book"]["book_ref"] == "asin:B0TREND001"
    assert books["Trend Book"]["projections"][0]["net_revenue"] == "180.00"
    assert books["New Book"]["status"] == "insufficient_data"
    assert books["New Book"]["projections"] is None
    assert books["New Book"]["months_of_history"] == 2


async def test_window_end_is_the_latest_import_not_today(client, org_a):
    """A book that stopped selling is projected from zeros, not from its old peak."""
    await _import(client, org_a, kdp_rows(LINEAR, title="Trend Book", asin="B0TREND001"))
    stopped = {f"2025-{m:02d}": "100.00" for m in range(1, 3)}
    await _import(client, org_a, kdp_rows(stopped, title="Stopped", asin="B0STOP0001"))

    body = (await client.get(f"{API}/books?window_months=6", headers=org_a.headers)).json()
    stopped_book = next(b for b in body["books"] if b["title"] == "Stopped")
    # Its own data ends in Feb, the portfolio's in Aug: the window is Mar..Aug, all zero.
    assert stopped_book["input_window"] == {"start": "2025-03", "end": "2025-08", "months": 6}
    assert {h["net_revenue"] for h in stopped_book["history"]} == {"0.00"}
    assert [p["net_revenue"] for p in stopped_book["projections"]] == ["0.00", "0.00", "0.00"]


async def test_org_b_gets_no_forecast_from_org_as_history(client, org_a, org_b):
    await _import(client, org_a, kdp_rows(LINEAR))

    portfolio = (await client.get(f"{API}/portfolio", headers=org_b.headers)).json()
    books = (await client.get(f"{API}/books", headers=org_b.headers)).json()

    assert portfolio["status"] == "insufficient_data" and portfolio["history"] == []
    assert books["books"] == [] and books["portfolio_window_end"] is None


async def test_parameter_bounds(client, org_a):
    for query in ("window_months=3", "window_months=37", "horizon_months=0", "horizon_months=13", "currency=EURO"):
        assert (await client.get(f"{API}/portfolio?{query}", headers=org_a.headers)).status_code == 422, query


def test_projection_is_floored_at_zero():
    falling = {f"2025-{m:02d}": Decimal(700 - 100 * m) for m in range(1, 7)}  # 600 .. 100
    result = project(falling, currency="USD", window_end="2025-06", window_months=12, horizon_months=3)
    assert [p.net_revenue for p in result.projections or []] == [Decimal("0.00")] * 3
    assert result.trend_per_month == Decimal("-100.00")
