"""P-17 (T-039): market data honesty.

No invented numbers on production paths in advertising, product_page_lab,
pricing_automation and market_intelligence; no fabricated reviews; a real
pricing recommendation. Real tokens from the ``org_a`` / ``org_b`` fixtures,
so the app's own auth and tenant guard run on every request.

Each test fails on main:

* advertising ``/ai/suggest-keywords`` returned ``random`` search volumes,
  bids and competition (two calls differed; volumes were ints);
* product-page ``/optimize-keywords`` returned random title-keyword volumes
  and hard-coded genre volumes;
* the A+ plan's social-proof module quoted an invented "Early Reader Review"
  and claimed "thousands of readers";
* a pricing strategy run returned ``recommended_price: None`` for every
  book; ``/pricing/recommendations`` did not exist;
* royalty analysis read a ``SalesData`` model that does not exist, so it was
  always empty and said every book was "priced within optimal royalty tiers";
* market intelligence silently served synthetic Amazon data when PA-API was
  not configured (and persisted it when tracking a competitor);
  ``/market/status`` did not exist; saving a search claimed success.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenant import tenant_bypass

pytestmark = pytest.mark.asyncio

API = "/api/v1"


async def _seed_book(db: AsyncSession, org_id: uuid.UUID, title: str = "Book"):
    from app.models.project import Book, Project, ProjectType

    with tenant_bypass("pytest: seeding"):
        project = Project(id=uuid.uuid4(), org_id=org_id, title="P", type=ProjectType.BOOK)
        db.add(project)
        await db.flush()
        book = Book(id=uuid.uuid4(), project_id=project.id, title=title)
        db.add(book)
        await db.flush()
        await db.commit()
    return book


# ---------------------------------------------------------------------------
# advertising: keyword suggestions
# ---------------------------------------------------------------------------


async def _seed_ads(db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID | None = None):
    from app.modules.advertising.models import AdSearchTerm, Campaign, KeywordBid

    with tenant_bypass("pytest: seeding"):
        campaign = Campaign(
            id=uuid.uuid4(),
            org_id=org_id,
            name="Camp",
            platform="amazon",
            campaign_type="sponsored_products",
            book_id=book_id,
        )
        db.add(campaign)
        await db.flush()
        db.add_all(
            [
                KeywordBid(id=uuid.uuid4(), campaign_id=campaign.id, keyword="cozy mystery", bid_amount=0.5),
                KeywordBid(id=uuid.uuid4(), campaign_id=campaign.id, keyword="cat detective", bid_amount=0.5),
                AdSearchTerm(
                    id=uuid.uuid4(),
                    campaign_id=campaign.id,
                    search_term="Village Sleuth Novels",
                    impressions=900,
                    clicks=12,
                    spend=Decimal("6.00"),
                    sales=Decimal("9.98"),
                    orders=2,
                ),
                AdSearchTerm(
                    id=uuid.uuid4(),
                    campaign_id=campaign.id,
                    search_term="amateur sleuth",
                    impressions=400,
                    clicks=20,
                    spend=Decimal("8.00"),
                    sales=Decimal("0"),
                    orders=0,
                ),
                # Already a keyword: must not be suggested again.
                AdSearchTerm(id=uuid.uuid4(), campaign_id=campaign.id, search_term="cozy mystery", clicks=5),
                # No clicks: not evidence of anything.
                AdSearchTerm(id=uuid.uuid4(), campaign_id=campaign.id, search_term="no click term", impressions=50),
            ]
        )
        await db.flush()
        await db.commit()
    return campaign


async def test_ads_suggest_keywords_is_deterministic_and_has_no_invented_numbers(
    client: AsyncClient, db_session: AsyncSession, org_a
):
    await _seed_ads(db_session, org_a.org_id)
    url = f"{API}/ads/ai/suggest-keywords"

    r1 = await client.post(url, json={}, headers=org_a.headers)
    r2 = await client.post(url, json={}, headers=org_a.headers)
    assert r1.status_code == 200, r1.text
    assert r1.json()["data"] == r2.json()["data"]  # same input, same output

    data = r1.json()["data"]
    kws = data["keywords"]
    assert data["data_state"] == "observed"
    assert all(k["search_volume"] is None for k in kws)
    assert all(k["suggested_bid"] is None for k in kws)
    assert all(k["competition"] is None for k in kws)

    # Observed search terms first, most orders first, with their measured metrics.
    assert [k["keyword"] for k in kws[:2]] == ["village sleuth novels", "amateur sleuth"]
    first = kws[0]
    assert first["source"] == "search_term_report"
    assert first["data_state"] == "observed"
    assert first["observed"] == {
        "impressions": 900,
        "clicks": 12,
        "spend": 6.0,
        "sales": 9.98,
        "orders": 2,
        "cpc": 0.5,
    }
    texts = [k["keyword"] for k in kws]
    assert "cozy mystery" not in texts  # already a keyword
    assert "no click term" not in texts

    ideas = [k for k in kws if k["source"] == "keyword_expansion"]
    assert ideas, "expansions of the org's own keywords are offered as ideas"
    assert all(k["data_state"] == "unavailable" and k["reason"] for k in ideas)
    assert all(k["observed"] is None for k in ideas)


async def test_ads_suggest_keywords_empty_org_is_explicitly_unavailable(client: AsyncClient, org_a):
    r = await client.post(f"{API}/ads/ai/suggest-keywords", json={}, headers=org_a.headers)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["keywords"] == []
    assert data["data_state"] == "unavailable"
    assert "No keywords or search-term reports" in data["data_note"]


async def test_ads_suggest_keywords_never_uses_another_orgs_data(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b
):
    campaign = await _seed_ads(db_session, org_a.org_id)
    r = await client.post(f"{API}/ads/ai/suggest-keywords", json={}, headers=org_b.headers)
    assert r.status_code == 200
    assert r.json()["data"]["keywords"] == []
    # Naming org A's book does not help either.
    r = await client.post(
        f"{API}/ads/ai/suggest-keywords", json={"book_id": str(campaign.book_id or uuid.uuid4())}, headers=org_b.headers
    )
    assert r.json()["data"]["keywords"] == []


async def test_ad_creative_templates_make_no_popularity_claim():
    from app.modules.advertising.creative_generator import AdCreativeGenerator
    from app.modules.advertising.schemas import CreativeGenerateRequest

    gen = AdCreativeGenerator(llm_client=None)
    resp = await gen.generate_creatives(
        CreativeGenerateRequest(book_title="Quiet Harbor", book_description="A mystery.", num_variations=10)
    )
    text = " ".join(f"{v.headline} {v.body_text} {v.reasoning}" for v in resp.variations).lower()
    for claim in ("thousands", "bestsell", "best-sell", "masterpiece", "social proof"):
        assert claim not in text
    prompt = gen._build_prompt(
        CreativeGenerateRequest(book_title="Quiet Harbor", book_description="A mystery."),
        {"headline_max_length": 50, "body_max_length": 150, "cta_options": ["Buy"], "guidelines": "g"},
    )
    assert "Do not invent reviews" in prompt


# ---------------------------------------------------------------------------
# product page lab: keyword optimizer + A+ social proof
# ---------------------------------------------------------------------------


async def test_optimize_keywords_is_deterministic_without_volumes(client: AsyncClient, org_a):
    body = {"current_keywords": [], "genre": "romance", "title": "Harbor Lights Forever Summer"}
    r1 = await client.post(f"{API}/product-page/optimize-keywords", json=body, headers=org_a.headers)
    r2 = await client.post(f"{API}/product-page/optimize-keywords", json=body, headers=org_a.headers)
    assert r1.status_code == 200, r1.text
    d1, d2 = r1.json()["data"], r2.json()["data"]
    assert d1["recommended"] == d2["recommended"]
    assert d1["optimal_seven"] == d2["optimal_seven"]
    assert len(d1["optimal_seven"]) == 7
    assert d1["data_state"] == "unavailable"
    assert "no keyword-data source" in d1["data_note"]
    assert all(r["search_volume"] is None and r["competition"] is None for r in d1["recommended"])
    assert {"harbor books", "lights books"} & {r["keyword"] for r in d1["recommended"]}
    # Claims KDP keyword guidelines rule out are not offered.
    assert not {"bestselling author", "award winning", "new release"} & {r["keyword"] for r in d1["recommended"]}


async def test_aplus_plan_without_reviews_has_a_marked_placeholder_not_a_quote(client: AsyncClient, org_a):
    r = await client.post(
        f"{API}/product-page/aplus-plan",
        json={"book_title": "Harbor Lights", "genre": "romance"},
        headers=org_a.headers,
    )
    assert r.status_code == 200, r.text
    modules = {m["module_type"]: m for m in r.json()["data"]["modules"]}
    social = modules["social_proof"]
    assert social["data_state"] == "placeholder"
    assert social["source_review_ids"] == []
    assert social["ai_copy"].startswith("[ADD REAL SOCIAL PROOF")
    all_copy = " ".join(m["ai_copy"] for m in modules.values())
    assert "Early Reader Review" not in all_copy
    assert "thousands of readers" not in all_copy.lower()
    assert "“" not in social["ai_copy"]
    assert "I've read" not in all_copy  # the old invented first-person quote
    assert "Why readers love" not in all_copy


async def _seed_reviews(db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID):
    from app.modules.review_intelligence.models import BookReview

    with tenant_bypass("pytest: seeding"):
        rows = [
            BookReview(
                id=uuid.uuid4(),
                org_id=org_id,
                book_id=book_id,
                source="amazon",
                reviewer_name="Dana K.",
                star_rating=5.0,
                body="I stayed up all night to finish it. The harbor scenes are unforgettable.",
                helpful_count=12,
            ),
            BookReview(
                id=uuid.uuid4(),
                org_id=org_id,
                book_id=book_id,
                source="goodreads",
                reviewer_name=None,
                star_rating=4.0,
                body="Warm and funny.",
                helpful_count=3,
            ),
            # Excluded: low rating, competitor review, empty body.
            BookReview(
                id=uuid.uuid4(), org_id=org_id, book_id=book_id, source="amazon", star_rating=2.0, body="Not for me."
            ),
            BookReview(
                id=uuid.uuid4(),
                org_id=org_id,
                book_id=book_id,
                source="amazon",
                star_rating=5.0,
                body="A competitor's praise",
                is_competitor=True,
            ),
            BookReview(id=uuid.uuid4(), org_id=org_id, book_id=book_id, source="amazon", star_rating=5.0, body=""),
        ]
        db.add_all(rows)
        await db.flush()
        await db.commit()
    return rows


async def test_aplus_social_proof_quotes_the_books_real_reviews(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b
):
    book = await _seed_book(db_session, org_a.org_id, "Harbor Lights")
    reviews = await _seed_reviews(db_session, org_a.org_id, book.id)
    body = {"book_title": "Harbor Lights", "genre": "romance", "book_id": str(book.id)}

    r = await client.post(f"{API}/product-page/aplus-plan", json=body, headers=org_a.headers)
    assert r.status_code == 200, r.text
    social = next(m for m in r.json()["data"]["modules"] if m["module_type"] == "social_proof")
    assert social["data_state"] == "from_reviews"
    assert social["source_review_ids"] == [str(reviews[0].id), str(reviews[1].id)]
    copy = social["ai_copy"]
    assert '"I stayed up all night to finish it. The harbor scenes are unforgettable."' in copy
    assert "Dana K., 5-star review on Amazon" in copy
    assert '"Warm and funny."' in copy and "A reader, 4-star review on Goodreads" in copy
    for excluded in ("Not for me.", "A competitor's praise"):
        assert excluded not in copy

    # Org B naming org A's book gets the placeholder, never org A's reviews.
    r = await client.post(f"{API}/product-page/aplus-plan", json=body, headers=org_b.headers)
    social_b = next(m for m in r.json()["data"]["modules"] if m["module_type"] == "social_proof")
    assert social_b["data_state"] == "placeholder"
    assert "harbor scenes" not in social_b["ai_copy"]
    assert social_b["source_review_ids"] == []


# ---------------------------------------------------------------------------
# pricing: recommendation from history, dashboard data
# ---------------------------------------------------------------------------


async def _seed_royalties(db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID, rows: list[tuple]):
    """rows: (list_price, days_ago_start, days, net_units, royalty)."""
    from app.modules.analytics.models import RoyaltyRecord

    now = datetime.now(UTC)
    with tenant_bypass("pytest: seeding"):
        for price, start_ago, days, units, royalty in rows:
            start = now - timedelta(days=start_ago)
            db.add(
                RoyaltyRecord(
                    id=uuid.uuid4(),
                    org_id=org_id,
                    book_id=book_id,
                    platform="kdp",
                    marketplace="US",
                    title="Harbor Lights",
                    format_type="ebook",
                    units_sold=units,
                    net_units=units,
                    list_price=Decimal(str(price)),
                    royalty_rate=Decimal("0.70"),
                    gross_revenue=Decimal(str(round(price * units, 2))),
                    net_revenue=Decimal(str(royalty)),
                    period_start=start,
                    period_end=start + timedelta(days=days),
                )
            )
        await db.flush()
        await db.commit()


HISTORY = [
    # $2.99 for 30 days: 300 units, $627.90 royalty -> 10 u/day, $20.93/day
    (2.99, 100, 30, 300, 627.90),
    # $4.99 for 30 days: 180 units, $628.74 royalty -> 6 u/day, $20.96/day
    (4.99, 60, 30, 180, 628.74),
    # $3.99 for 30 days: 250 units, $698.25 royalty -> 8.33 u/day, $23.275/day
    (3.99, 30, 30, 250, 698.25),
    # A duplicate import of the $3.99 period must not double it.
    (3.99, 30, 30, 250, 698.25),
    # KU page reads carry no list price: not a price point.
    (0.0, 30, 30, 0, 55.00),
]


async def _create_strategy(client: AsyncClient, tenant, book_ids: list[str], type_: str, config: dict | None = None):
    r = await client.post(
        f"{API}/pricing/strategies",
        json={"type": type_, "name": f"{type_} strategy", "book_ids": book_ids, "config": config or {}},
        headers=tenant.headers,
    )
    assert r.status_code == 201, r.text
    return r.json()["data"]["id"]


async def test_strategy_run_recommends_from_royalty_history_with_method(
    client: AsyncClient, db_session: AsyncSession, org_a
):
    book = await _seed_book(db_session, org_a.org_id)
    await _seed_royalties(db_session, org_a.org_id, book.id, HISTORY)

    sid = await _create_strategy(client, org_a, [str(book.id)], "value_based")
    r = await client.post(f"{API}/pricing/strategies/{sid}/run", headers=org_a.headers)
    assert r.status_code == 200, r.text
    [rec] = r.json()["data"]["recommendations"]
    assert rec["data_state"] == "ok"
    assert rec["recommended_price"] == 3.99
    assert rec["current_price"] == 3.99  # latest list price seen
    assert "royalty per day" in rec["method"]
    assert "$23.27 royalty/day at $3.99" in rec["reason"]
    by_price = {e["price"]: e for e in rec["evidence"]}
    assert set(by_price) == {2.99, 3.99, 4.99}
    assert by_price[3.99]["net_units"] == 250  # duplicate import counted once
    assert by_price[3.99]["days_observed"] == 30

    # Same input, same output.
    r2 = await client.post(f"{API}/pricing/strategies/{sid}/run", headers=org_a.headers)
    rec2 = r2.json()["data"]["recommendations"][0]
    assert {k: v for k, v in rec2.items()} == rec


async def test_penetration_and_clamp(client: AsyncClient, db_session: AsyncSession, org_a):
    book = await _seed_book(db_session, org_a.org_id)
    await _seed_royalties(db_session, org_a.org_id, book.id, HISTORY)

    sid = await _create_strategy(client, org_a, [str(book.id)], "penetration")
    rec = (await client.post(f"{API}/pricing/strategies/{sid}/run", headers=org_a.headers)).json()["data"][
        "recommendations"
    ][0]
    assert rec["recommended_price"] == 2.99  # most units per day
    assert "net units sold per day" in rec["method"]

    sid = await _create_strategy(client, org_a, [str(book.id)], "value_based", {"min_price": 4.49})
    rec = (await client.post(f"{API}/pricing/strategies/{sid}/run", headers=org_a.headers)).json()["data"][
        "recommendations"
    ][0]
    assert rec["recommended_price"] == 4.49
    assert "raised to the strategy minimum $4.49" in rec["reason"]


async def test_insufficient_history_is_explicit(client: AsyncClient, db_session: AsyncSession, org_a):
    book = await _seed_book(db_session, org_a.org_id)
    empty_book = await _seed_book(db_session, org_a.org_id, "Empty")
    # One price point only, and a second with too few days.
    await _seed_royalties(db_session, org_a.org_id, book.id, [(2.99, 60, 30, 100, 200.0), (3.99, 20, 5, 10, 30.0)])

    sid = await _create_strategy(client, org_a, [str(book.id), str(empty_book.id), "not-a-uuid"], "dynamic")
    recs = (await client.post(f"{API}/pricing/strategies/{sid}/run", headers=org_a.headers)).json()["data"][
        "recommendations"
    ]
    one, empty, bad = recs
    assert one["data_state"] == "insufficient_data"
    assert one["recommended_price"] is None
    assert "found 1 of 2 price point(s)" in one["reason"]
    assert empty["data_state"] == "insufficient_data"
    assert empty["recommended_price"] is None and empty["current_price"] is None
    assert "No royalty records" in empty["reason"]
    assert bad["data_state"] == "invalid_book_id"


async def test_competitive_match_and_promotional(client: AsyncClient, db_session: AsyncSession, org_a):
    from app.modules.pricing_automation.models import CompetitorPrice

    book = await _seed_book(db_session, org_a.org_id)
    with tenant_bypass("pytest: seeding"):
        for asin, price in (("B000000001", 2.99), ("B000000002", 3.99), ("B000000003", 5.99)):
            db_session.add(
                CompetitorPrice(
                    id=uuid.uuid4(),
                    org_id=org_a.org_id,
                    book_id=book.id,
                    competitor_asin=asin,
                    competitor_title=asin,
                    price=price,
                )
            )
        await db_session.commit()

    sid = await _create_strategy(client, org_a, [str(book.id)], "competitive_match")
    rec = (await client.post(f"{API}/pricing/strategies/{sid}/run", headers=org_a.headers)).json()["data"][
        "recommendations"
    ][0]
    assert rec["data_state"] == "ok"
    assert rec["recommended_price"] == 3.99  # median of 2.99 / 3.99 / 5.99

    sid = await _create_strategy(
        client,
        org_a,
        [str(book.id)],
        "competitive_match",
        {"competitive_position": "below_average", "below_average_amount": 0.5},
    )
    rec = (await client.post(f"{API}/pricing/strategies/{sid}/run", headers=org_a.headers)).json()["data"][
        "recommendations"
    ][0]
    assert rec["recommended_price"] == 3.82  # mean 4.32 less 0.50

    sid = await _create_strategy(client, org_a, [str(book.id)], "promotional")
    rec = (await client.post(f"{API}/pricing/strategies/{sid}/run", headers=org_a.headers)).json()["data"][
        "recommendations"
    ][0]
    assert rec["data_state"] == "not_applicable" and rec["recommended_price"] is None


async def test_recommendations_endpoint_and_two_org_negative(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b
):
    book = await _seed_book(db_session, org_a.org_id)
    await _seed_royalties(db_session, org_a.org_id, book.id, HISTORY)
    await _create_strategy(client, org_a, [str(book.id)], "value_based")

    r = await client.get(f"{API}/pricing/recommendations", headers=org_a.headers)
    assert r.status_code == 200, r.text
    [rec] = r.json()["data"]
    assert rec["recommended_price"] == 3.99 and rec["strategy_name"] == "value_based strategy"

    # Org B sees none of org A's strategies...
    assert (await client.get(f"{API}/pricing/recommendations", headers=org_b.headers)).json()["data"] == []
    # ...and a strategy of its own naming org A's book learns nothing about it.
    await _create_strategy(client, org_b, [str(book.id)], "value_based")
    [rec_b] = (await client.get(f"{API}/pricing/recommendations", headers=org_b.headers)).json()["data"]
    assert rec_b["data_state"] == "insufficient_data"
    assert rec_b["recommended_price"] is None and rec_b["current_price"] is None
    assert rec_b["evidence"] == []


async def test_royalty_analysis_reads_royalty_records_and_is_honest_when_empty(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b
):
    r = await client.get(f"{API}/pricing/royalty-analysis", params={"period": "120d"}, headers=org_a.headers)
    data = r.json()["data"]
    assert data["rows"] == []
    assert data["optimization_tips"] == [
        "No royalty records for this period yet. Import a royalty report to see the breakdown."
    ]

    book = await _seed_book(db_session, org_a.org_id)
    await _seed_royalties(db_session, org_a.org_id, book.id, HISTORY)
    data = (
        await client.get(f"{API}/pricing/royalty-analysis", params={"period": "120d"}, headers=org_a.headers)
    ).json()["data"]
    [row] = data["rows"]
    assert row["units"] == 300 + 180 + 250
    assert row["royalty"] == round(627.90 + 628.74 + 698.25 + 55.00, 2)
    assert row["price"] == 3.99

    # Org B: none of it.
    data_b = (
        await client.get(f"{API}/pricing/royalty-analysis", params={"period": "120d"}, headers=org_b.headers)
    ).json()["data"]
    assert data_b["rows"] == [] and data_b["totals"]["total_royalty"] == 0


# ---------------------------------------------------------------------------
# market intelligence: not connected = say so
# ---------------------------------------------------------------------------


@pytest.fixture
def no_paapi(monkeypatch):
    for var in ("AMAZON_PAAPI_ACCESS_KEY", "AMAZON_PAAPI_SECRET_KEY", "AMAZON_PAAPI_PARTNER_TAG"):
        monkeypatch.delenv(var, raising=False)


async def test_market_status_says_not_connected(client: AsyncClient, org_a, no_paapi):
    r = await client.get(f"{API}/market/status", headers=org_a.headers)
    assert r.status_code == 200
    body = r.json()
    assert body["data_source"] == "not_connected"
    assert body["connected"] is False
    assert "not connected" in body["message"]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/market/categories", None),
        ("GET", "/market/categories/154606011/analysis", None),
        ("POST", "/market/keywords/research", {"keywords": ["self help"]}),
        ("POST", "/market/keyword-research", {"keywords": ["self help"]}),
        ("GET", "/market/keywords/suggestions?genre=romance", None),
        ("POST", "/market/analyze-niche", {"niche": "cozy mystery"}),
        ("GET", "/market/trends?keyword=cozy", None),
    ],
)
async def test_market_data_endpoints_refuse_when_not_connected(
    client: AsyncClient, org_a, no_paapi, method, path, body
):
    r = await client.request(method, f"{API}{path}", json=body, headers=org_a.headers)
    assert r.status_code == 503, r.text
    err = r.json()["error"]
    assert err["code"] == "MARKET_DATA_NOT_CONNECTED"
    assert err["details"] == [{"data_source": "not_connected"}]


async def test_tracking_a_competitor_without_paapi_persists_nothing(
    client: AsyncClient, db_session: AsyncSession, org_a, no_paapi
):
    from app.models.market import CompetitorBook

    r = await client.post(f"{API}/market/competitors/track", json={"asin": "B000000001"}, headers=org_a.headers)
    assert r.status_code == 503
    with tenant_bypass("pytest: count"):
        count = (await db_session.execute(select(func.count()).select_from(CompetitorBook))).scalar_one()
    assert count == 0


async def test_db_backed_market_endpoints_still_work_when_not_connected(client: AsyncClient, org_a, no_paapi):
    assert (await client.get(f"{API}/market/competitors", headers=org_a.headers)).json() == []
    assert (await client.get(f"{API}/market/snapshots", headers=org_a.headers)).json() == []


async def test_injected_sample_client_is_labelled_sample(client: AsyncClient, org_a, monkeypatch):
    from app.modules.market_intelligence import service as mi_service
    from app.modules.market_intelligence.amazon_client import MockAmazonClient

    monkeypatch.setattr(mi_service, "get_amazon_client", MockAmazonClient)
    status = (await client.get(f"{API}/market/status", headers=org_a.headers)).json()
    assert status == {
        "data_source": "sample",
        "connected": True,
        "message": "Sample data: synthetic figures for testing, not Amazon data.",
    }
    kw = (
        await client.post(f"{API}/market/keywords/research", json={"keywords": ["x y"]}, headers=org_a.headers)
    ).json()
    assert kw["data_source"] == "sample" and kw["keywords"][0]["data_source"] == "sample"
    niche = (await client.post(f"{API}/market/analyze-niche", json={"niche": "cozy"}, headers=org_a.headers)).json()
    assert niche["data_source"] == "sample"
    assert niche["avg_monthly_revenue"] is None  # no invented conversion-rate revenue
    analysis = (await client.get(f"{API}/market/categories/154606011/analysis", headers=org_a.headers)).json()
    assert analysis["data_source"] == "sample"
    trends = (await client.get(f"{API}/market/trends", params={"category_id": "18574"}, headers=org_a.headers)).json()
    assert trends["data_source"] == "sample"
    assert trends["trends"] == []  # no invented "stable" category trend


async def test_save_search_does_not_claim_success(client: AsyncClient, org_a):
    r = await client.post(f"{API}/market/searches/abc/save", json={}, headers=org_a.headers)
    assert r.status_code == 501
    assert "nothing was saved" in r.text
