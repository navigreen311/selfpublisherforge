"""P-05 T-019: /api/v1/royalties -- import over HTTP, breakdowns, roles, two orgs.

Fails on main: the royalties router is an empty P-00 skeleton (every path 404).
"""

from __future__ import annotations

import base64
from decimal import Decimal

API = "/api/v1/royalties"


async def _import(client, tenant, platform, text):
    resp = await client.post(f"{API}/import", json={"platform": platform, "csv_text": text}, headers=tenant.headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _import_all(client, tenant, kdp_csv, ingram_csv, d2d_csv):
    await _import(client, tenant, "kdp", kdp_csv)
    await _import(client, tenant, "ingram_spark", ingram_csv)
    await _import(client, tenant, "auto", d2d_csv)


async def test_import_twice_over_http_gives_identical_totals(client, org_a, kdp_csv, ingram_csv, d2d_csv):
    await _import_all(client, org_a, kdp_csv, ingram_csv, d2d_csv)
    first = (await client.get(f"{API}/summary", headers=org_a.headers)).json()

    again = await _import(client, org_a, "kdp", base64.b64encode(kdp_csv.encode()).decode())
    assert (again["records_created"], again["records_updated"], again["records_unchanged"]) == (0, 0, 10)
    await _import(client, org_a, "ingram_spark", ingram_csv)
    await _import(client, org_a, "draft2digital", d2d_csv)
    second = (await client.get(f"{API}/summary", headers=org_a.headers)).json()

    assert second == first
    assert first["totals"] == [
        {
            "currency": "USD",
            "net_revenue": "7778.42",
            "gross_revenue": first["totals"][0]["gross_revenue"],
            "net_units": first["totals"][0]["net_units"],
            "records": 19,
        }
    ]
    assert [(m["month"], m["net_revenue"]) for m in first["monthly"]] == [
        ("2026-01", "2276.17"),
        ("2026-02", "2582.60"),
        ("2026-03", "2919.65"),
    ]
    assert first["has_data"] is True


async def test_platform_breakdown(client, org_a, kdp_csv, ingram_csv, d2d_csv):
    await _import_all(client, org_a, kdp_csv, ingram_csv, d2d_csv)

    body = (await client.get(f"{API}/breakdown/platforms", headers=org_a.headers)).json()

    rows = {r["platform"]: r for r in body["rows"]}
    assert {p: Decimal(r["net_revenue"]) for p, r in rows.items()} == {
        "kdp": Decimal("6863.20"),
        "ingram_spark": Decimal("736.00"),
        "draft2digital": Decimal("179.22"),
    }
    assert rows["kdp"]["records"] == 10 and rows["kdp"]["books"] == 1
    assert [r["platform"] for r in body["rows"]] == ["kdp", "ingram_spark", "draft2digital"]  # by revenue


async def test_book_breakdown_without_catalogue_books(client, org_a, kdp_csv, ingram_csv, d2d_csv):
    await _import_all(client, org_a, kdp_csv, ingram_csv, d2d_csv)
    body = (await client.get(f"{API}/breakdown/books", headers=org_a.headers)).json()
    # No book in the catalogue: each distributor's identifier is its own reference.
    assert {r["book_ref"]: r["net_revenue"] for r in body["rows"]} == {
        "asin:B0ABC12345": "6863.20",
        "isbn:9781234567890": "736.00",
        "title:keto cookbook secrets": "179.22",
    }


async def test_book_breakdown_merges_platforms_for_a_catalogue_book(
    client, org_a, make_book, kdp_csv, ingram_csv, d2d_csv
):
    book = await make_book(org_a.org_id, title="Keto Cookbook Secrets", isbn="9781234567890", asin="B0ABC12345")
    await _import_all(client, org_a, kdp_csv, ingram_csv, d2d_csv)

    body = (await client.get(f"{API}/breakdown/books", headers=org_a.headers)).json()

    assert len(body["rows"]) == 1
    row = body["rows"][0]
    assert row["book_ref"] == f"book:{book.id}"
    assert row["book_id"] == str(book.id)
    assert row["net_revenue"] == "7778.42"
    assert row["platforms"] == ["draft2digital", "ingram_spark", "kdp"]


async def test_window_filters_and_validation(client, org_a, kdp_csv):
    await _import(client, org_a, "kdp", kdp_csv)

    feb = (await client.get(f"{API}/breakdown/platforms?start=2026-02-01&end=2026-02-28", headers=org_a.headers)).json()
    assert feb["rows"][0]["net_revenue"] == "2270.40"
    assert feb["window"] == {"start": "2026-02-01", "end": "2026-02-28", "basis": feb["window"]["basis"]}

    bad = await client.get(f"{API}/summary?start=2026-03-01&end=2026-01-01", headers=org_a.headers)
    assert bad.status_code == 422

    page = (await client.get(f"{API}/records?limit=4&offset=0&platform=kdp", headers=org_a.headers)).json()
    assert page["total"] == 10 and len(page["items"]) == 4
    assert page["items"][0]["period_start"].startswith("2026-03")


async def test_currencies_are_never_added_together(client, org_a):
    text = (
        "Royalty Date,ASIN,Title,Marketplace,Units Sold,Royalty,Currency\n"
        "2026-01,B0X,Book,Amazon.com,1,10.00,USD\n"
        "2026-01,B0X,Book,Amazon.co.uk,1,8.00,GBP\n"
    )
    await _import(client, org_a, "kdp", text)

    body = (await client.get(f"{API}/breakdown/platforms", headers=org_a.headers)).json()

    assert sorted((t["currency"], t["net_revenue"]) for t in body["totals"]) == [("GBP", "8.00"), ("USD", "10.00")]


async def test_unparseable_platform_or_header_is_422(client, org_a):
    resp = await client.post(
        f"{API}/import", json={"platform": "auto", "csv_text": "a,b\n1,2\n"}, headers=org_a.headers
    )
    assert resp.status_code == 422
    resp = await client.post(
        f"{API}/import", json={"platform": "smashwords", "csv_text": "a,b\n1,2\n"}, headers=org_a.headers
    )
    assert resp.status_code == 422


async def test_import_needs_a_finance_role(client, org_a, make_member, kdp_csv):
    for role in ("viewer", "writer"):
        headers = await make_member(org_a.org_id, role)
        resp = await client.post(f"{API}/import", json={"platform": "kdp", "csv_text": kdp_csv}, headers=headers)
        assert resp.status_code == 403, role
        # the old analytics endpoint is the same path and the same rule
        resp = await client.post(
            "/api/v1/analytics/royalties/import",
            json={"platform": "kdp", "file_content": base64.b64encode(kdp_csv.encode()).decode()},
            headers=headers,
        )
        assert resp.status_code == 403, role
        # reads stay open to every member
        assert (await client.get(f"{API}/summary", headers=headers)).status_code == 200

    editor = await make_member(org_a.org_id, "editor")
    resp = await client.post(f"{API}/import", json={"platform": "kdp", "csv_text": kdp_csv}, headers=editor)
    assert resp.status_code == 200


async def test_analytics_import_endpoint_uses_the_same_idempotent_path(client, org_a, kdp_csv):
    payload = {"platform": "kdp", "file_content": base64.b64encode(kdp_csv.encode()).decode()}
    first = await client.post("/api/v1/analytics/royalties/import", json=payload, headers=org_a.headers)
    second = await client.post("/api/v1/analytics/royalties/import", json=payload, headers=org_a.headers)

    assert first.json()["records_created"] == 10
    assert second.json()["records_unchanged"] == 10 and second.json()["records_imported"] == 0
    summary = (await client.get(f"{API}/summary", headers=org_a.headers)).json()
    assert summary["totals"][0]["net_revenue"] == "6863.20"


async def test_org_b_sees_none_of_org_as_royalties(client, org_a, org_b, kdp_csv):
    await _import(client, org_a, "kdp", kdp_csv)

    for path in ("/summary", "/breakdown/books", "/breakdown/platforms", "/records"):
        body = (await client.get(f"{API}{path}", headers=org_b.headers)).json()
        assert "B0ABC12345" not in str(body), path
        assert "Keto" not in str(body), path
    summary = (await client.get(f"{API}/summary", headers=org_b.headers)).json()
    assert summary["has_data"] is False and summary["totals"] == []
