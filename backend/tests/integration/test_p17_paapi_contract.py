"""P-17: PA-API 5.0 contract tests for ``LiveAmazonClient``.

The JSON files in ``tests/fixtures/paapi/`` are **contract fixtures, not
recordings**: hand-written to the documented PA-API 5.0 response shapes for
``SearchItems``, ``GetItems`` and ``GetBrowseNodes`` (each file says so in its
``_fixture`` field). respx serves them at the documented endpoint paths, and
these tests check that the live client sends a signed request to the right
place and parses the documented fields -- and that it does not dress up a
field PA-API does not provide (search volume, CPC, review counts) as data.

Fails on main: the client posted to ``/paapi5/SearchItems`` (PA-API paths are
lower case), reported ``TotalResultCount`` as ``search_volume``, defaulted
``competition`` to 0.5 / ``relevance_score`` to 50, and reported zero reviews
for items PA-API returns no review data for.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from app.modules.market_intelligence.amazon_client import LiveAmazonClient

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "paapi"
HOST = "https://webservices.amazon.com"


def _fixture(name: str) -> dict:
    data = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    assert data["_fixture"].startswith("contract fixture, not a recording")
    return data


@pytest.fixture
def client() -> LiveAmazonClient:
    return LiveAmazonClient(
        access_key="AKIDEXAMPLE",
        secret_key="not-a-real-secret",  # test value, never sent anywhere real
        partner_tag="example-20",
        min_request_interval=0.0,
    )


@pytest.mark.asyncio
@respx.mock
async def test_search_items_request_is_signed_and_sent_to_the_documented_path(client):
    route = respx.post(f"{HOST}/paapi5/searchitems").mock(
        return_value=httpx.Response(200, json=_fixture("searchitems.json"))
    )

    await client.search_products("cozy mystery", max_results=10)

    assert route.called
    request = route.calls.last.request
    assert request.headers["X-Amz-Target"] == "com.amazon.paapi5.v1.ProductAdvertisingAPIv1.SearchItems"
    assert request.headers["Content-Encoding"] == "amz-1.0"
    auth = request.headers["Authorization"]
    assert auth.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/us-east-1/ProductAdvertisingAPI/aws4_request" in auth
    assert "not-a-real-secret" not in auth
    body = json.loads(request.content)
    assert body["Keywords"] == "cozy mystery"
    assert body["PartnerTag"] == "example-20"
    assert body["PartnerType"] == "Associates"


@pytest.mark.asyncio
@respx.mock
async def test_search_items_fixture_parses_into_competitor_summaries(client):
    respx.post(f"{HOST}/paapi5/searchitems").mock(return_value=httpx.Response(200, json=_fixture("searchitems.json")))

    items = await client.search_products("cozy mystery", max_results=10)

    assert [i.asin for i in items] == ["B0FIXTURE1", "B0FIXTURE2"]
    first, second = items
    assert first.title == "Fixture Title One"
    assert first.author == "Ann Author"  # the author contributor, not the editor listed first
    assert first.price == 4.99
    assert first.bsr == 1200
    assert first.image_url.endswith("fixture1._SL160_.jpg")
    # PA-API has no review data: not measured, not zero.
    assert first.reviews_count is None
    assert first.rating is None
    # An item without offers or images has no price / image, not a default.
    assert second.price is None
    assert second.image_url is None
    assert second.bsr == 4800


@pytest.mark.asyncio
@respx.mock
async def test_keyword_data_reports_result_count_not_search_volume(client):
    respx.post(f"{HOST}/paapi5/searchitems").mock(return_value=httpx.Response(200, json=_fixture("searchitems.json")))

    [kw] = await client.get_keyword_data(["cozy mystery"])

    assert kw.keyword == "cozy mystery"
    assert kw.result_count == 3412
    assert kw.avg_bsr == 3000.0
    assert kw.search_volume is None
    assert kw.cpc is None
    assert kw.competition is None
    assert kw.relevance_score is None
    assert kw.trend is None and kw.trend_data == []
    assert kw.data_source == "amazon_paapi"


@pytest.mark.asyncio
@respx.mock
async def test_get_items_fixture_parses_product_detail(client):
    route = respx.post(f"{HOST}/paapi5/getitems").mock(return_value=httpx.Response(200, json=_fixture("getitems.json")))

    detail = await client.get_product_detail("B0FIXTURE1")

    assert route.calls.last.request.headers["X-Amz-Target"].endswith(".GetItems")
    assert json.loads(route.calls.last.request.content)["ItemIds"] == ["B0FIXTURE1"]
    assert detail is not None
    assert (detail.asin, detail.title, detail.price, detail.bsr) == ("B0FIXTURE1", "Fixture Title One", 4.99, 1200)

    history = await client.get_bsr_history("B0FIXTURE1")
    assert [p.bsr for p in history] == [1200]  # one real snapshot; PA-API has no history


@pytest.mark.asyncio
@respx.mock
async def test_get_browse_nodes_fixture_parses_category_tree(client):
    respx.post(f"{HOST}/paapi5/getbrowsenodes").mock(
        return_value=httpx.Response(200, json=_fixture("getbrowsenodes.json"))
    )

    [root] = await client.get_category_tree()

    assert root["id"] == "154606011"
    assert root["name"] == "Kindle Store"
    assert [c["id"] for c in root["children"]] == ["157028011", "2245146011"]
    assert root["book_count"] is None  # PA-API gives no count; none invented


@pytest.mark.asyncio
@respx.mock
async def test_error_response_yields_no_data(client, monkeypatch):
    # The client backs off once on 429; skip the real sleep.
    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr("app.modules.market_intelligence.amazon_client.asyncio.sleep", _no_sleep)
    respx.post(f"{HOST}/paapi5/searchitems").mock(
        return_value=httpx.Response(429, json=_fixture("error_toomanyrequests.json"))
    )

    assert await client.search_products("cozy mystery") == []
    [kw] = await client.get_keyword_data(["cozy mystery"])
    assert kw.result_count is None and kw.search_volume is None


@pytest.mark.asyncio
@respx.mock
async def test_marketplace_selects_host(client):
    route = respx.post("https://webservices.amazon.co.uk/paapi5/searchitems").mock(
        return_value=httpx.Response(200, json=_fixture("searchitems.json"))
    )
    await client.search_products("cozy mystery", marketplace="UK", max_results=1)
    assert route.called
    assert "/eu-west-1/ProductAdvertisingAPI/" in route.calls.last.request.headers["Authorization"]
