"""P-18: competitor finder endpoints read stored rows; marketing ARC wired and honest.

On main, ten competitor endpoints were stubs (constant lists, echoed bodies,
``{"status": "removed"}`` without touching a row), the frontend called three
competitor routes that did not exist, the ARC detail / recipients / reminder
calls hit routes that did not exist, and ARC "send" marked copies as sent
without sending any email. Every test here fails on main.

Real app, real (SQLite) DB, two organisations from tests/conftest.py. Market
data and SMTP are replaced only at their outer boundary (the market client
factory, ``smtplib.SMTP``); the LLM through fake providers, as in FX-06.
"""

from __future__ import annotations

import smtplib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.config import get_settings
from app.core.tenant import tenant_bypass
from app.models.marketing import ARCCampaign, ARCCampaignStatus, ARCRecipient, ARCRecipientStatus
from app.modules.competitor_finder.models import (
    CompetitorAlert,
    CompetitorAnalysis,
    CompetitorBook,
    CompetitorReview,
    GapAnalysisResult,
    WeaknessSignal,
)
from app.modules.llm_orchestration import factory
from app.modules.llm_orchestration.providers.base import (
    BaseLLMProvider,
    LLMRequest,
    LLMResponse,
    LLMStreamChunk,
)
from app.modules.llm_orchestration.router_config import ProviderName
from app.modules.market_intelligence import amazon_client
from app.modules.market_intelligence.schemas import CompetitorSummary
from app.modules.notifications import email_channel

C = "/api/v1/competitors"
M = "/api/v1/marketing"


# ---------------------------------------------------------------------------
# Seeding helpers (explicit bypass: seeding crosses orgs on purpose)
# ---------------------------------------------------------------------------


async def _seed(db, *rows):
    with tenant_bypass("p18 test seed"):
        for r in rows:
            db.add(r)
        await db.commit()
    return rows


def _book(org_id, asin: str, **kw) -> CompetitorBook:
    return CompetitorBook(
        id=uuid.uuid4(),
        org_id=org_id,
        asin=asin,
        title=kw.pop("title", f"Book {asin}"),
        reviews_count=kw.pop("reviews_count", 0),
        metadata_json=kw.pop("metadata_json", {"data_source": "live"}),
        **kw,
    )


# ---------------------------------------------------------------------------
# Market data boundary
# ---------------------------------------------------------------------------


class LiveClientDouble:
    """Stands in for LiveAmazonClient (the factory's real-credentials branch)."""

    def __init__(self, products: dict[str, CompetitorSummary]) -> None:
        self.products = products

    async def get_product_detail(self, asin: str, marketplace: str = "US"):
        return self.products.get(asin)

    async def search_products(self, keywords, category_id=None, marketplace="US", max_results=20):
        return [p for p in self.products.values() if keywords.lower() in p.title.lower()][:max_results]


@pytest.fixture
def no_market_credentials(monkeypatch):
    for var in ("AMAZON_PAAPI_ACCESS_KEY", "AMAZON_PAAPI_SECRET_KEY", "AMAZON_PAAPI_PARTNER_TAG"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def live_market(monkeypatch):
    def install(products: dict[str, CompetitorSummary]) -> None:
        monkeypatch.setattr(amazon_client, "get_amazon_client", lambda: LiveClientDouble(products))

    return install


# ---------------------------------------------------------------------------
# Tracked competitors
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_add_without_market_data_stores_only_the_identifier(client, org_a, org_b, no_market_credentials):
    """The dev mock client's synthetic data must not be stored as real."""
    before = await client.get(C, headers=org_a.headers)
    assert before.status_code == 200
    assert before.json()["total"] == 0

    resp = await client.post(
        C, json={"identifier": "b0abc12345", "type": "asin", "title": "My rival"}, headers=org_a.headers
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["asin"] == "B0ABC12345"
    assert body["title"] == "My rival"
    assert body["data_source"] == "unavailable"
    assert body["bsr"] is None and body["price"] is None and body["rating"] is None
    assert body["data_note"]

    listed = (await client.get(C, headers=org_a.headers)).json()
    assert listed["total"] == 1
    assert listed["competitors"][0]["id"] == body["id"]

    # Org B sees none of it.
    assert (await client.get(C, headers=org_b.headers)).json()["total"] == 0


@pytest.mark.asyncio
async def test_add_with_live_market_data_stores_the_lookup(client, org_a, live_market):
    live_market(
        {
            "B0LIVE0001": CompetitorSummary(
                asin="B0LIVE0001", title="Live Title", author="Real Author", bsr=1234, price=9.99, reviews_count=77
            )
        }
    )
    resp = await client.post(C, json={"identifier": "B0LIVE0001", "type": "asin"}, headers=org_a.headers)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["title"] == "Live Title"
    assert body["author"] == "Real Author"
    assert body["bsr"] == 1234
    assert body["price"] == 9.99
    assert body["review_count"] == 77
    assert body["data_source"] == "live"

    hist = (await client.get(f"{C}/{body['id']}/bsr-history", headers=org_a.headers)).json()
    assert [p["bsr"] for p in hist["data"]] == [1234]


@pytest.mark.asyncio
async def test_add_by_url_and_title(client, org_a, live_market, no_market_credentials):
    url = "https://www.amazon.com/Some-Book/dp/B0URL00001/ref=sr_1_1"
    # No live source: URL still works (identifier only), title search is 503.
    resp = await client.post(C, json={"identifier": url, "type": "url"}, headers=org_a.headers)
    assert resp.status_code == 201, resp.text
    assert resp.json()["asin"] == "B0URL00001"

    bad = await client.post(C, json={"identifier": "https://example.com/x", "type": "url"}, headers=org_a.headers)
    assert bad.status_code == 422

    no_search = await client.post(C, json={"identifier": "Some Book", "type": "title"}, headers=org_a.headers)
    assert no_search.status_code == 503
    assert no_search.json()["error"]["code"] == "MARKET_DATA_UNAVAILABLE"

    live_market({"B0TITLE001": CompetitorSummary(asin="B0TITLE001", title="Gardening For Everyone", bsr=50)})
    found = await client.post(C, json={"identifier": "gardening", "type": "title"}, headers=org_a.headers)
    assert found.status_code == 201, found.text
    assert found.json()["asin"] == "B0TITLE001"


@pytest.mark.asyncio
async def test_duplicate_and_cross_org_asin(client, org_a, org_b, no_market_credentials):
    payload = {"identifier": "B0DUP00001", "type": "asin"}
    assert (await client.post(C, json=payload, headers=org_a.headers)).status_code == 201
    assert (await client.post(C, json=payload, headers=org_a.headers)).status_code == 409
    # Unique per (org_id, asin) since migration 046 (P-24): org B tracks the
    # same book in its own row, and org A's row is untouched.
    b_resp = await client.post(C, json=payload, headers=org_b.headers)
    assert b_resp.status_code == 201, b_resp.text
    assert (await client.post(C, json=payload, headers=org_b.headers)).status_code == 409
    a_list = (await client.get(C, headers=org_a.headers)).json()
    b_list = (await client.get(C, headers=org_b.headers)).json()
    assert a_list["total"] == 1 and b_list["total"] == 1
    assert a_list["competitors"][0]["id"] != b_list["competitors"][0]["id"]


@pytest.mark.asyncio
async def test_list_sorts_by_stored_values(client, db_session, org_a):
    await _seed(
        db_session,
        _book(org_a.org_id, "B0SORT0001", bsr_current=300, rating=4.1),
        _book(org_a.org_id, "B0SORT0002", bsr_current=100, rating=3.0),
        _book(org_a.org_id, "B0SORT0003", bsr_current=None, rating=4.9),
    )
    by_bsr = (await client.get(C, params={"sort": "bsr"}, headers=org_a.headers)).json()
    assert [c["asin"] for c in by_bsr["competitors"]] == ["B0SORT0002", "B0SORT0001", "B0SORT0003"]
    by_rating = (await client.get(C, params={"sort": "rating", "order": "desc"}, headers=org_a.headers)).json()
    assert [c["asin"] for c in by_rating["competitors"]] == ["B0SORT0003", "B0SORT0001", "B0SORT0002"]
    assert (await client.get(C, params={"sort": "nonsense"}, headers=org_a.headers)).status_code == 422


@pytest.mark.asyncio
async def test_remove_stops_tracking_and_is_org_scoped(client, db_session, org_a, org_b):
    (book,) = await _seed(db_session, _book(org_a.org_id, "B0DEL00001"))
    assert (await client.delete(f"{C}/{book.id}", headers=org_b.headers)).status_code == 404
    assert (await client.get(C, headers=org_a.headers)).json()["total"] == 1

    assert (await client.delete(f"{C}/{book.id}", headers=org_a.headers)).status_code == 200
    assert (await client.get(C, headers=org_a.headers)).json()["total"] == 0
    assert (await client.delete(f"{C}/{book.id}", headers=org_a.headers)).status_code == 404


@pytest.mark.asyncio
async def test_bsr_history_comes_from_the_stored_points(client, db_session, org_a, org_b):
    now = datetime.now(UTC)
    points = [
        {"date": (now - timedelta(days=200)).isoformat(), "bsr": 9000, "price": 5.0},
        {"date": (now - timedelta(days=20)).isoformat(), "bsr": 4000, "price": 6.0},
        {"date": (now - timedelta(days=2)).isoformat(), "bsr": 3500, "price": None},
    ]
    (book,) = await _seed(db_session, _book(org_a.org_id, "B0BSR00001", bsr_current=3500, bsr_history=points))

    r90 = (await client.get(f"{C}/{book.id}/bsr-history", params={"period": "90d"}, headers=org_a.headers)).json()
    assert [p["bsr"] for p in r90["data"]] == [4000, 3500]
    rall = (await client.get(f"{C}/{book.id}/bsr-history", params={"period": "all"}, headers=org_a.headers)).json()
    assert [p["bsr"] for p in rall["data"]] == [9000, 4000, 3500]
    assert rall["data_source"] == "live"

    listed = (await client.get(C, headers=org_a.headers)).json()["competitors"][0]
    assert listed["bsr_change"] == -500  # rank number fell = improved

    assert (
        await client.get(f"{C}/{book.id}/bsr-history", params={"period": "x"}, headers=org_a.headers)
    ).status_code == 422
    assert (await client.get(f"{C}/{book.id}/bsr-history", headers=org_b.headers)).status_code == 404


@pytest.mark.asyncio
async def test_reviews_come_from_stored_rows(client, db_session, org_a, org_b):
    (book,) = await _seed(db_session, _book(org_a.org_id, "B0REV00001"))
    now = datetime.now(UTC)
    await _seed(
        db_session,
        CompetitorReview(competitor_book_id=book.id, rating=5, title="Loved it", review_date=now, helpful_votes=1),
        CompetitorReview(
            competitor_book_id=book.id, rating=1, title="Thin", review_date=now - timedelta(days=3), helpful_votes=9
        ),
    )
    r = (await client.get(f"{C}/{book.id}/reviews", headers=org_a.headers)).json()
    assert r["total"] == 2
    assert [x["title"] for x in r["reviews"]] == ["Loved it", "Thin"]
    helpful = (await client.get(f"{C}/{book.id}/reviews", params={"sort": "helpful"}, headers=org_a.headers)).json()
    assert helpful["reviews"][0]["title"] == "Thin"
    neg = (await client.get(f"{C}/{book.id}/reviews", params={"sentiment": "negative"}, headers=org_a.headers)).json()
    assert [x["title"] for x in neg["reviews"]] == ["Thin"]
    assert (await client.get(f"{C}/{book.id}/reviews", headers=org_b.headers)).status_code == 404


async def _book_with_analysis(db, org_id, asin: str, weakness: str):
    # Unique title: the orchestration service caches completions by prompt similarity.
    book = _book(
        org_id,
        asin,
        title=f"Book {asin} {uuid.uuid4().hex}",
        bsr_current=1000,
        price=12.5,
        rating=3.9,
        reviews_count=40,
    )
    analysis = CompetitorAnalysis(id=uuid.uuid4(), org_id=org_id, book_id=book.id, status="completed")
    signal = WeaknessSignal(
        analysis_id=analysis.id, category="content_quality", severity="high", signal_text=weakness, confidence=0.9
    )
    await _seed(db, book, analysis, signal)
    return book, analysis


@pytest.mark.asyncio
async def test_compare_uses_stored_figures_and_weaknesses(client, db_session, org_a, org_b, monkeypatch):
    a, _ = await _book_with_analysis(db_session, org_a.org_id, "B0CMP00001", "Too few recipes")
    b, _ = await _book_with_analysis(db_session, org_a.org_id, "B0CMP00002", "Poor formatting")

    resp = await client.post(f"{C}/compare", json={"book_ids": [str(a.id), str(b.id)]}, headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    books = {x["id"]: x for x in resp.json()["books"]}
    assert books[str(a.id)]["weaknesses"] == ["Too few recipes"]
    assert books[str(b.id)]["price"] == 12.5
    assert resp.json()["strategy"] is None
    assert resp.json()["feature_list"] == []

    # Org B cannot compare org A's books.
    other = await client.post(f"{C}/compare", json={"book_ids": [str(a.id), str(b.id)]}, headers=org_b.headers)
    assert other.status_code == 404

    # Strategy needs an LLM: 503 with placeholder keys only.
    monkeypatch.setattr(
        factory,
        "get_settings",
        lambda: SimpleNamespace(ANTHROPIC_API_KEY="YOUR_ANTHROPIC_API_KEY_HERE", OPENAI_API_KEY=""),
    )
    no_llm = await client.post(
        f"{C}/compare", json={"book_ids": [str(a.id), str(b.id)], "generate_strategy": True}, headers=org_a.headers
    )
    assert no_llm.status_code == 503
    assert no_llm.json()["error"]["code"] == "LLM_PROVIDER_NOT_CONFIGURED"


class FakeAnthropic(BaseLLMProvider):
    def __init__(self, content: str) -> None:
        self.content = content
        self.requests: list[LLMRequest] = []

    @property
    def provider_name(self) -> str:
        return "anthropic"

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(model_id=request.model_id, content=self.content, finish_reason="end_turn")

    async def generate_stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamChunk]:  # type: ignore[override]
        yield LLMStreamChunk(delta=self.content)

    async def health_check(self) -> bool:
        return True


@pytest.mark.asyncio
async def test_compare_strategy_comes_from_the_llm_with_stored_facts(client, db_session, org_a, monkeypatch):
    tag = uuid.uuid4().hex
    a, _ = await _book_with_analysis(db_session, org_a.org_id, "B0STR00001", f"Outdated advice {tag}")
    b, _ = await _book_with_analysis(db_session, org_a.org_id, "B0STR00002", f"No index {tag}")
    provider = FakeAnthropic("Lead with up-to-date advice.")
    monkeypatch.setattr(
        factory, "get_settings", lambda: SimpleNamespace(ANTHROPIC_API_KEY="sk-ant-x", OPENAI_API_KEY="")
    )
    monkeypatch.setitem(factory.DEFAULT_PROVIDER_FACTORIES, ProviderName.ANTHROPIC, lambda _k: provider)

    resp = await client.post(
        f"{C}/compare",
        json={"book_ids": [str(a.id), str(b.id)], "my_project_id": str(a.id), "generate_strategy": True},
        headers=org_a.headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["strategy"] == "Lead with up-to-date advice."
    prompt = provider.requests[0].prompt
    assert f"Outdated advice {tag}" in prompt and f"No index {tag}" in prompt and "MY BOOK" in prompt


@pytest.mark.asyncio
async def test_analyses_and_gap_analysis_read_back(client, db_session, org_a, org_b):
    book, analysis = await _book_with_analysis(db_session, org_a.org_id, "B0ANA00001", "Typos")
    gap = GapAnalysisResult(id=uuid.uuid4(), org_id=org_a.org_id, niche="keto", books_analyzed=3, status="completed")
    await _seed(db_session, gap)

    listed = (await client.get(f"{C}/analyses", headers=org_a.headers)).json()
    assert [x["id"] for x in listed] == [str(analysis.id)]
    assert (await client.get(f"{C}/analyses", headers=org_b.headers)).json() == []

    detail = await client.get(f"{C}/analyses/{analysis.id}", headers=org_a.headers)
    assert detail.status_code == 200, detail.text
    assert [w["signal_text"] for w in detail.json()["weaknesses"]] == ["Typos"]
    assert detail.json()["book"]["asin"] == "B0ANA00001"
    assert (await client.get(f"{C}/analyses/{analysis.id}", headers=org_b.headers)).status_code == 404

    g = await client.get(f"{C}/gap-analysis/{gap.id}", headers=org_a.headers)
    assert g.status_code == 200 and g.json()["niche"] == "keto"
    assert (await client.get(f"{C}/gap-analysis/{gap.id}", headers=org_b.headers)).status_code == 404


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_alerts_update_delete_history(client, db_session, org_a, org_b):
    (alert,) = await _seed(
        db_session,
        CompetitorAlert(
            id=uuid.uuid4(), org_id=org_a.org_id, alert_type="rating_drop", severity="warning", title="Rating fell"
        ),
    )
    # rating_drop is what the periodic checker writes; GET /alerts used to 500 on it.
    listed = await client.get(f"{C}/alerts", headers=org_a.headers)
    assert listed.status_code == 200, listed.text
    assert [a["id"] for a in listed.json()] == [str(alert.id)]

    # Org B: 404 and the row is unchanged.
    assert (await client.patch(f"{C}/alerts/{alert.id}", json={"read": True}, headers=org_b.headers)).status_code == 404
    assert (await client.delete(f"{C}/alerts/{alert.id}", headers=org_b.headers)).status_code == 404
    assert (await client.get(f"{C}/alerts", headers=org_a.headers)).json()[0]["read"] is False

    upd = await client.patch(f"{C}/alerts/{alert.id}", json={"read": True, "dismissed": True}, headers=org_a.headers)
    assert upd.status_code == 200 and upd.json()["read"] is True
    assert (await client.get(f"{C}/alerts", headers=org_a.headers)).json() == []

    hist = (await client.get(f"{C}/alerts/history", headers=org_a.headers)).json()
    assert hist["total"] == 1
    assert hist["events"][0]["dismissed"] is True and hist["events"][0]["delivered_channels"] == ["in_app"]
    assert (await client.get(f"{C}/alerts/history", headers=org_b.headers)).json()["total"] == 0

    assert (await client.delete(f"{C}/alerts/{alert.id}", headers=org_a.headers)).status_code == 200
    assert (await client.get(f"{C}/alerts/history", headers=org_a.headers)).json()["total"] == 0


@pytest.mark.asyncio
async def test_alert_rule_creation_is_removed(client, org_a):
    resp = await client.post(f"{C}/alerts", json={"name": "x", "alert_type": "bsr_drop"}, headers=org_a.headers)
    assert resp.status_code == 405


# ---------------------------------------------------------------------------
# Marketing ARC
# ---------------------------------------------------------------------------


async def _campaign(db, org, *recipients: tuple[str, str, ARCRecipientStatus]):
    camp = ARCCampaign(
        id=uuid.uuid4(),
        org_id=org.org_id,
        book_id=uuid.uuid4(),
        name="Spring <ARC>",
        cover_letter="Thanks for reading <b>early</b>!",
        book_file_url="https://files.example.com/book.epub",
        status=ARCCampaignStatus.DRAFT,
        total_copies=len(recipients),
        sent_copies=sum(1 for r in recipients if r[2] == ARCRecipientStatus.SENT),
        created_by=org.user_id,
    )
    rows = [ARCRecipient(campaign_id=camp.id, name=n, email=e, status=s) for n, e, s in recipients]
    await _seed(db, camp, *rows)
    return camp


class FakeSMTP:
    """smtplib.SMTP at the network edge; refuses addresses in ``refuse``."""

    sent: list = []
    refuse: set[str] = set()

    def __init__(self, host, port):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        pass

    def login(self, *a):
        pass

    def send_message(self, msg):
        if msg["To"] in self.refuse:
            raise smtplib.SMTPRecipientsRefused({msg["To"]: (550, b"no")})
        FakeSMTP.sent.append(msg)


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.sent = []
    FakeSMTP.refuse = set()
    monkeypatch.setattr(get_settings(), "SMTP_HOST", "smtp.test")
    monkeypatch.setattr(email_channel.smtplib, "SMTP", FakeSMTP)
    return FakeSMTP


@pytest.fixture
def no_smtp(monkeypatch):
    monkeypatch.setattr(get_settings(), "SMTP_HOST", None)


@pytest.mark.asyncio
async def test_arc_detail_and_add_recipients_round_trip(client, db_session, org_a, org_b):
    camp = await _campaign(db_session, org_a, ("Ann", "ann@example.com", ARCRecipientStatus.PENDING))

    got = await client.get(f"{M}/arc/{camp.id}", headers=org_a.headers)
    assert got.status_code == 200, got.text
    assert [r["email"] for r in got.json()["data"]["recipients"]] == ["ann@example.com"]
    assert (await client.get(f"{M}/arc/{camp.id}", headers=org_b.headers)).status_code == 404

    body = {"recipients": [{"name": "Bob", "email": "bob@example.com"}]}
    added = await client.post(f"{M}/arc/{camp.id}/recipients", json=body, headers=org_a.headers)
    assert added.status_code == 201, added.text
    assert added.json()["data"]["total_copies"] == 2
    assert sorted(r["email"] for r in added.json()["data"]["recipients"]) == ["ann@example.com", "bob@example.com"]
    assert (await client.post(f"{M}/arc/{camp.id}/recipients", json=body, headers=org_b.headers)).status_code == 404

    bad = {"recipients": [{"name": "Eve", "email": "eve@example.com\r\nBcc: x@y.z"}]}
    assert (await client.post(f"{M}/arc/{camp.id}/recipients", json=bad, headers=org_a.headers)).status_code == 422

    again = (await client.get(f"{M}/arc/{camp.id}", headers=org_a.headers)).json()["data"]
    assert again["total_copies"] == 2


@pytest.mark.asyncio
async def test_arc_send_without_email_configured_changes_nothing(client, db_session, org_a, no_smtp):
    camp = await _campaign(db_session, org_a, ("Ann", "ann@example.com", ARCRecipientStatus.PENDING))
    resp = await client.post(f"{M}/arc/{camp.id}/send", json={}, headers=org_a.headers)
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "EMAIL_NOT_CONFIGURED"
    data = (await client.get(f"{M}/arc/{camp.id}", headers=org_a.headers)).json()["data"]
    assert data["sent_copies"] == 0
    assert data["recipients"][0]["status"] == "pending"


@pytest.mark.asyncio
async def test_arc_send_emails_each_recipient_and_reports_failures(client, db_session, org_a, org_b, smtp):
    camp = await _campaign(
        db_session,
        org_a,
        ("Ann", "ann@example.com", ARCRecipientStatus.PENDING),
        ("Bob", "bob@example.com", ARCRecipientStatus.PENDING),
    )
    smtp.refuse = {"bob@example.com"}

    assert (await client.post(f"{M}/arc/{camp.id}/send", json={}, headers=org_b.headers)).status_code == 404
    assert smtp.sent == []

    resp = await client.post(f"{M}/arc/{camp.id}/send", json={}, headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    out = resp.json()
    assert out["delivery"]["attempted"] == 2
    assert out["delivery"]["sent"] == 1
    assert [f["email"] for f in out["delivery"]["failed"]] == ["bob@example.com"]
    statuses = {r["email"]: r["status"] for r in out["data"]["recipients"]}
    assert statuses == {"ann@example.com": "sent", "bob@example.com": "failed"}
    assert out["data"]["sent_copies"] == 1
    assert out["data"]["status"] == "active"

    (msg,) = smtp.sent
    assert msg["To"] == "ann@example.com"
    html_part = next(p for p in msg.walk() if p.get_content_type() == "text/html").get_payload(decode=True).decode()
    assert "&lt;b&gt;early&lt;/b&gt;" in html_part  # author text escaped
    assert "https://files.example.com/book.epub" in html_part

    # Retrying sends to the failed recipient only.
    smtp.refuse = set()
    retry = (await client.post(f"{M}/arc/{camp.id}/send", json={}, headers=org_a.headers)).json()
    assert retry["delivery"] == {"attempted": 1, "sent": 1, "failed": []}
    assert retry["data"]["status"] == "completed"


@pytest.mark.asyncio
async def test_arc_reminder_emails_this_campaigns_unreviewed_recipients(client, db_session, org_a, org_b, smtp):
    camp = await _campaign(
        db_session,
        org_a,
        ("Ann", "ann@example.com", ARCRecipientStatus.SENT),
        ("Cy", "cy@example.com", ARCRecipientStatus.REVIEWED),
        ("Di", "di@example.com", ARCRecipientStatus.PENDING),
    )
    await _campaign(db_session, org_a, ("Other", "other@example.com", ARCRecipientStatus.SENT))

    assert (await client.post(f"{M}/arc/{camp.id}/send-reminder", json={}, headers=org_b.headers)).status_code == 404
    resp = await client.post(f"{M}/arc/{camp.id}/send-reminder", json={}, headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["delivery"] == {"attempted": 1, "sent": 1, "failed": []}
    assert [m["To"] for m in smtp.sent] == ["ann@example.com"]
    assert len(resp.json()["data"]["settings"]["reminders"]) == 1


@pytest.mark.asyncio
async def test_arc_delete_and_old_routes_gone(client, db_session, org_a, org_b):
    camp = await _campaign(db_session, org_a, ("Ann", "ann@example.com", ARCRecipientStatus.PENDING))
    assert (await client.delete(f"{M}/arc/{camp.id}", headers=org_b.headers)).status_code == 404
    assert (await client.delete(f"{M}/arc/{camp.id}", headers=org_a.headers)).status_code == 200
    assert (await client.get(f"{M}/arc/{camp.id}", headers=org_a.headers)).status_code == 404
    assert (await client.get(M + "/arc", headers=org_a.headers)).json()["total_count"] == 0

    for path in (f"{M}/arc-campaigns/{camp.id}/recipients", f"{M}/arc-campaigns/{camp.id}/send-reminder"):
        assert (await client.post(path, json=[], headers=org_a.headers)).status_code == 404
