"""P-07 / T-025: the formerly hollow review-intelligence endpoints are real.

Each view is asserted to CHANGE when the stored reviews change (the old
handlers returned constants: total 347, {"id": "stub"}, empty lists), LLM
features answer 503 without a provider key and never return placeholder
text, and every authenticated endpoint is checked against a second org.
All of these fail on main.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from app.config import get_settings
from tests.p07.conftest import API, seed_review

pytestmark = pytest.mark.asyncio

GEN = "app.modules.review_intelligence.generation.generate_text"


@pytest.fixture
def no_llm_keys(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "ANTHROPIC_API_KEY", "YOUR_ANTHROPIC_API_KEY_HERE")
    monkeypatch.setattr(s, "OPENAI_API_KEY", "")


# ---------------------------------------------------------------------------
# Ingestion: manual add + CSV import
# ---------------------------------------------------------------------------


async def test_add_review_by_hand_and_list_it(client, org_a, org_b, book_a, book_b):
    body = {"book_id": str(book_a), "source": "goodreads", "star_rating": 4.5, "body": "Gripping", "title": "Yes"}
    resp = await client.post(API, json=body, headers=org_a.headers)
    assert resp.status_code == 201, resp.text
    created = resp.json()
    assert created["is_read"] is False and created["widget_published"] is False

    listed = (await client.get(API, headers=org_a.headers)).json()
    assert [r["id"] for r in listed["items"]] == [created["id"]]
    assert (await client.get(API, headers=org_b.headers)).json()["items"] == []

    # A book id from another org is 404, not a row pointing at someone else's book.
    resp = await client.post(API, json={**body, "book_id": str(book_b)}, headers=org_a.headers)
    assert resp.status_code == 404


async def test_csv_import_counts_duplicates_and_errors(client, org_a, org_b, book_a):
    csv_text = (
        "rating,title,body,reviewer_name,review_date,verified_purchase,source_review_id\n"
        "5,Loved it,Amazing characters,Ann,2026-11-01,yes,R1\n"
        "2,Meh,Slow and boring,Bob,2026-11-02T10:00:00Z,no,R2\n"
        "9,Bad,Out of range,Cy,,,R3\n"
        "4,Dup,Same id again,Di,,,R1\n"
        ",No rating,,,,,R4\n"
    )
    payload = {"book_id": str(book_a), "source": "amazon", "csv_text": csv_text}
    resp = await client.post(f"{API}/import", json=payload, headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    result = resp.json()
    assert result["imported"] == 2
    assert result["skipped_duplicates"] == 1
    assert sorted(e["row"] for e in result["errors"]) == [4, 6]

    # Re-importing the same file adds nothing new.
    again = (await client.post(f"{API}/import", json=payload, headers=org_a.headers)).json()
    assert again["imported"] == 0 and again["skipped_duplicates"] == 3

    # Store review ids are unique per org, not globally: org B can import R1 too,
    # but not into org A's book.
    assert (await client.post(f"{API}/import", json=payload, headers=org_b.headers)).status_code == 404

    stats = (await client.get(f"{API}/stats", headers=org_a.headers)).json()
    assert stats["total"] == 2


async def test_csv_import_needs_a_rating_column(client, org_a, book_a):
    resp = await client.post(
        f"{API}/import", json={"book_id": str(book_a), "csv_text": "title,body\nx,y\n"}, headers=org_a.headers
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Stats
# ---------------------------------------------------------------------------


async def test_stats_are_computed_from_stored_reviews(client, db_session, org_a, org_b, book_a):
    empty = (await client.get(f"{API}/stats", headers=org_a.headers)).json()
    assert empty["total"] == 0 and empty["avg_rating"] is None and empty["sentiment_score"] is None
    assert "genre_avg_velocity" not in empty  # no genre data source: not invented

    now = datetime.now(UTC)
    await seed_review(db_session, org_a.org_id, book_a, star_rating=5.0, sentiment="positive", sentiment_score=1.0)
    low = await seed_review(
        db_session, org_a.org_id, book_a, star_rating=1.0, sentiment="negative", sentiment_score=0.0
    )
    await seed_review(db_session, org_a.org_id, book_a, star_rating=4.0, review_date=now - timedelta(days=400))
    await seed_review(db_session, org_a.org_id, book_a, star_rating=3.0, is_competitor=True)

    stats = (await client.get(f"{API}/stats", headers=org_a.headers)).json()
    assert stats["total"] == 3  # competitor review excluded
    assert stats["avg_rating"] == round((5 + 1 + 4) / 3, 2)
    assert stats["rating_distribution"] == {"1": 1, "2": 0, "3": 0, "4": 1, "5": 1}
    assert stats["needs_attention"] == 1
    assert stats["analyzed_count"] == 2
    assert stats["sentiment_score"] == 75  # mean(1.0, 0.0) -> 0.5 -> 75/100
    assert stats["this_month"] >= 2 and stats["book_count"] == 1
    assert stats["velocity"] == 0.5  # 2 reviews in the last 4 weeks

    # Triage changes it: reading the 1-star review clears "needs attention".
    resp = await client.patch(f"{API}/{low.id}", json={"read": True}, headers=org_a.headers)
    assert resp.status_code == 200 and resp.json()["is_read"] is True
    assert (await client.get(f"{API}/stats", headers=org_a.headers)).json()["needs_attention"] == 0

    # Org B sees none of it.
    other = (await client.get(f"{API}/stats", headers=org_b.headers)).json()
    assert other["total"] == 0


# ---------------------------------------------------------------------------
# Sentiment trend
# ---------------------------------------------------------------------------


async def test_sentiment_trend_buckets_months(client, db_session, org_a, org_b, book_a):
    trend = (await client.get(f"{API}/sentiment-trend", params={"period": "3m"}, headers=org_a.headers)).json()
    assert len(trend["data"]) == 3 and all(p["review_count"] == 0 for p in trend["data"])
    assert "genre_avg" not in trend["data"][0]

    await seed_review(db_session, org_a.org_id, book_a, star_rating=2.0, sentiment="negative", sentiment_score=-1.0)
    await seed_review(db_session, org_a.org_id, book_a, star_rating=4.0)
    trend = (await client.get(f"{API}/sentiment-trend", params={"period": "3m"}, headers=org_a.headers)).json()
    current = trend["data"][-1]
    assert current["date"] == datetime.now(UTC).strftime("%Y-%m")
    assert current["review_count"] == 2
    assert current["avg_rating"] == 3.0
    assert current["sentiment_score"] == 0

    assert (
        await client.get(f"{API}/sentiment-trend", params={"period": "5y"}, headers=org_a.headers)
    ).status_code == 422
    other = (await client.get(f"{API}/sentiment-trend", headers=org_b.headers)).json()
    assert sum(p["review_count"] for p in other["data"]) == 0


# ---------------------------------------------------------------------------
# Insights + book summaries
# ---------------------------------------------------------------------------


async def test_insights_derive_from_stored_analysis(client, db_session, org_a, org_b, book_a):
    empty = (await client.get(f"{API}/insights", headers=org_a.headers)).json()
    assert empty["positive_themes"] == [] and empty["action_items"] == [] and empty["total_reviews"] == 0
    assert "ai_summary" not in empty

    await seed_review(
        db_session,
        org_a.org_id,
        book_a,
        star_rating=5.0,
        body="The dragons were magnificent",
        sentiment="positive",
        sentiment_score=0.9,
        themes={"themes": ["characters", "world_building"]},
    )
    await seed_review(
        db_session,
        org_a.org_id,
        book_a,
        star_rating=1.0,
        body="Typos everywhere, dragons aside",
        sentiment="negative",
        sentiment_score=-0.8,
        themes={"themes": ["editing"]},
    )
    data = (await client.get(f"{API}/insights", headers=org_a.headers)).json()
    assert {t["theme"] for t in data["positive_themes"]} == {"characters", "world_building"}
    assert [t["theme"] for t in data["negative_themes"]] == ["editing"]
    words = {k["text"]: k for k in data["keyword_cloud"]}
    assert words["dragons"]["value"] == 2
    assert words["magnificent"]["sentiment"] == "positive"
    assert words["typos"]["sentiment"] == "negative"
    assert data["analyzed_count"] == 2 and data["action_items"]
    assert sum(w["count"] for w in data["velocity_data"]) == 2

    other = (await client.get(f"{API}/insights", headers=org_b.headers)).json()
    assert other["keyword_cloud"] == []


async def test_book_summaries_per_book(client, db_session, org_a, org_b, book_a):
    assert (await client.get(f"{API}/book-summaries", headers=org_a.headers)).json() == []
    await seed_review(db_session, org_a.org_id, book_a, star_rating=5.0, sentiment="positive", sentiment_score=1.0)
    await seed_review(db_session, org_a.org_id, book_a, star_rating=3.0)
    summaries = (await client.get(f"{API}/book-summaries", headers=org_a.headers)).json()
    assert len(summaries) == 1
    s = summaries[0]
    assert s["book_id"] == str(book_a) and s["title"] == "Org A's Novel"
    assert s["review_count"] == 2 and s["rating"] == 4.0 and s["positive_pct"] == 100.0
    assert (await client.get(f"{API}/book-summaries", headers=org_b.headers)).json() == []


# ---------------------------------------------------------------------------
# LLM features: 503 without a key, real parsing with one
# ---------------------------------------------------------------------------


async def test_llm_endpoints_503_without_a_provider_key(client, db_session, org_a, book_a, no_llm_keys):
    await seed_review(db_session, org_a.org_id, book_a, body="Something to summarise")
    calls = [
        ("/insights/summary", {}),
        ("/optimize-back-matter", {"current_text": "Please review my book"}),
        ("/email-sequences/generate", {"book_id": str(book_a)}),
    ]
    for path, body in calls:
        resp = await client.post(f"{API}{path}", json=body, headers=org_a.headers)
        assert resp.status_code == 503, (path, resp.text)


async def test_summary_prompt_is_built_from_stored_reviews(client, db_session, org_a, org_b, book_a):
    await seed_review(db_session, org_a.org_id, book_a, body="UNIQUE-PRAISE-TOKEN", star_rating=5.0)
    with patch(GEN, new=AsyncMock(return_value="Readers loved it.")) as gen:
        resp = await client.post(f"{API}/insights/summary", json={"book_id": str(book_a)}, headers=org_a.headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["summary"] == "Readers loved it." and resp.json()["review_count"] == 1
        assert "UNIQUE-PRAISE-TOKEN" in gen.await_args.args[0]

        # Org B has nothing to summarise and cannot point at org A's book.
        assert (await client.post(f"{API}/insights/summary", json={}, headers=org_b.headers)).status_code == 422
        resp = await client.post(f"{API}/insights/summary", json={"book_id": str(book_a)}, headers=org_b.headers)
        assert resp.status_code == 404
        assert gen.await_count == 1


async def test_back_matter_parses_model_json_and_rejects_garbage(client, org_a):
    answer = '```json\n{"score": 140, "improved_text": "Thank you for reading!", "tips": ["Be brief", ""]}\n```'
    with patch(GEN, new=AsyncMock(return_value=answer)):
        resp = await client.post(
            f"{API}/optimize-back-matter", json={"current_text": "Review pls"}, headers=org_a.headers
        )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"score": 100, "improved_text": "Thank you for reading!", "tips": ["Be brief"]}

    with patch(GEN, new=AsyncMock(return_value="I cannot help with that")):
        resp = await client.post(
            f"{API}/optimize-back-matter", json={"current_text": "Review pls"}, headers=org_a.headers
        )
    assert resp.status_code == 503


async def test_email_sequence_uses_the_book_and_is_org_scoped(client, org_a, org_b, book_a):
    answer = '[{"send_day": 3, "subject": "Hi", "body": "Enjoying it? [REVIEW_LINK]"}]'
    with patch(GEN, new=AsyncMock(return_value=answer)) as gen:
        resp = await client.post(
            f"{API}/email-sequences/generate", json={"book_id": str(book_a), "timing": [3]}, headers=org_a.headers
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["emails"] == [{"subject": "Hi", "body": "Enjoying it? [REVIEW_LINK]", "send_day": 3}]
        assert "Org A's Novel" in gen.await_args.args[0]
        resp = await client.post(
            f"{API}/email-sequences/generate", json={"book_id": str(book_a)}, headers=org_b.headers
        )
        assert resp.status_code == 404
        assert gen.await_count == 1


# ---------------------------------------------------------------------------
# Alert rules + history
# ---------------------------------------------------------------------------


async def test_alert_rules_crud_and_scoping(client, org_a, org_b, book_a, book_b):
    resp = await client.post(
        f"{API}/alerts/rules",
        json={"alert_type": "negative_spike", "book_id": str(book_a), "config": {"negative_spike_pct": 25}},
        headers=org_a.headers,
    )
    assert resp.status_code == 201, resp.text
    rule = resp.json()
    assert rule["id"] != "stub" and rule["book_title"] == "Org A's Novel" and rule["active"] is True

    assert [r["id"] for r in (await client.get(f"{API}/alerts/rules", headers=org_a.headers)).json()] == [rule["id"]]
    assert (await client.get(f"{API}/alerts/rules", headers=org_b.headers)).json() == []

    rid = rule["id"]
    assert (
        await client.patch(f"{API}/alerts/rules/{rid}", json={"active": False}, headers=org_b.headers)
    ).status_code == 404
    assert (await client.delete(f"{API}/alerts/rules/{rid}", headers=org_b.headers)).status_code == 404
    resp = await client.patch(f"{API}/alerts/rules/{rid}", json={"active": False}, headers=org_a.headers)
    assert resp.status_code == 200 and resp.json()["active"] is False
    assert (await client.delete(f"{API}/alerts/rules/{rid}", headers=org_a.headers)).status_code == 204
    assert (await client.get(f"{API}/alerts/rules", headers=org_a.headers)).json() == []

    # Validation: other org's book, unknown thresholds, a channel that delivers nothing.
    bad = [
        {"alert_type": "velocity_drop", "book_id": str(book_b)},
        {"alert_type": "velocity_drop", "config": {"made_up": 1}},
        {"alert_type": "velocity_drop", "delivery_channels": ["email"]},
        {"alert_type": "weekly_summary"},
    ]
    codes = [(await client.post(f"{API}/alerts/rules", json=b, headers=org_a.headers)).status_code for b in bad]
    assert codes == [404, 422, 422, 422]


async def test_rules_decide_which_checks_run(db_session, org_a, book_a, tenant_ctx):
    from app.modules.review_intelligence.alerts import DEFAULT_THRESHOLDS, active_rule_plan
    from app.modules.review_intelligence.models import ReviewAlertRule
    from app.modules.review_intelligence.schemas import AlertType

    with tenant_ctx(org_a.org_id):
        assert await active_rule_plan(db_session, org_a.org_id, book_a) is None  # no rules: every check
        db_session.add_all(
            [
                ReviewAlertRule(org_id=org_a.org_id, alert_type="velocity_drop", config={}, active=True),
                ReviewAlertRule(
                    org_id=org_a.org_id,
                    book_id=book_a,
                    alert_type="velocity_drop",
                    config={"velocity_drop_pct": -10.0},
                    active=True,
                ),
                ReviewAlertRule(org_id=org_a.org_id, alert_type="negative_spike", config={}, active=False),
                ReviewAlertRule(org_id=org_a.org_id, book_id=uuid.uuid4(), alert_type="rating_decline", active=True),
            ]
        )
        await db_session.flush()
        plan = await active_rule_plan(db_session, org_a.org_id, book_a)
    assert set(plan) == {AlertType.VELOCITY_DROP}
    assert plan[AlertType.VELOCITY_DROP] == {**DEFAULT_THRESHOLDS, "velocity_drop_pct": -10.0}


async def test_alert_history_lists_fired_alerts(client, db_session, org_a, org_b, book_a):
    from app.core.tenant import tenant_bypass
    from app.modules.review_intelligence.models import ReviewAlert

    assert (await client.get(f"{API}/alerts/history", headers=org_a.headers)).json() == []
    with tenant_bypass("pytest: seed alert"):
        db_session.add(
            ReviewAlert(
                org_id=org_a.org_id,
                book_id=book_a,
                alert_type="negative_spike",
                severity="high",
                title="Negative spike",
                description="3 negative reviews this week",
                is_acknowledged=False,
            )
        )
        await db_session.commit()
    history = (await client.get(f"{API}/alerts/history", headers=org_a.headers)).json()
    assert len(history) == 1
    assert history[0]["message"] == "3 negative reviews this week"
    assert history[0]["book_title"] == "Org A's Novel" and history[0]["read"] is False
    assert (await client.get(f"{API}/alerts/history", headers=org_b.headers)).json() == []


# ---------------------------------------------------------------------------
# ARC campaigns
# ---------------------------------------------------------------------------


async def test_arc_campaigns_are_stored_and_scoped(client, org_a, org_b, book_a):
    assert (await client.get(f"{API}/arc-campaigns", headers=org_a.headers)).json() == []
    resp = await client.post(
        f"{API}/arc-campaigns", json={"book_id": str(book_a), "name": "Launch ARC"}, headers=org_a.headers
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()
    assert created["id"] != "stub" and created["status"] == "draft" and created["recipients"] == []

    listed = (await client.get(f"{API}/arc-campaigns", headers=org_a.headers)).json()
    assert [c["id"] for c in listed] == [created["id"]]
    assert (await client.get(f"{API}/arc-campaigns", headers=org_b.headers)).json() == []
    resp = await client.post(
        f"{API}/arc-campaigns", json={"book_id": str(book_a), "name": "Steal"}, headers=org_b.headers
    )
    assert resp.status_code == 404


async def test_fake_send_reminder_endpoint_is_gone(client, org_a):
    resp = await client.post(f"{API}/arc-campaigns/{uuid.uuid4()}/send-reminder", headers=org_a.headers)
    assert resp.status_code in (404, 405)


# ---------------------------------------------------------------------------
# Review triage: org scoping
# ---------------------------------------------------------------------------


async def test_review_triage_is_org_scoped(client, db_session, org_a, org_b, book_a):
    review = await seed_review(db_session, org_a.org_id, book_a, star_rating=2.0)
    resp = await client.patch(f"{API}/{review.id}", json={"flagged": True}, headers=org_b.headers)
    assert resp.status_code == 404
    assert (await client.delete(f"{API}/{review.id}", headers=org_b.headers)).status_code == 404

    resp = await client.patch(
        f"{API}/{review.id}", json={"flagged": True, "flag_notes": "check this"}, headers=org_a.headers
    )
    assert resp.json()["is_flagged"] is True and resp.json()["flag_notes"] == "check this"
    assert (await client.delete(f"{API}/{review.id}", headers=org_a.headers)).status_code == 204
    assert (await client.get(f"{API}/stats", headers=org_a.headers)).json()["total"] == 0


async def test_feed_filters_by_book_and_returns_triage_fields(client, db_session, org_a, book_a):
    from tests.p07.conftest import seed_book

    other = await seed_book(db_session, org_a.org_id, "Second")
    await seed_review(db_session, org_a.org_id, book_a, body="in A")
    await seed_review(db_session, org_a.org_id, other, body="in second")
    page = (await client.get(API, params={"book_id": str(book_a)}, headers=org_a.headers)).json()
    assert [r["body"] for r in page["items"]] == ["in A"] and page["total_count"] == 1
    assert {"is_read", "is_flagged", "widget_published"} <= set(page["items"][0])
