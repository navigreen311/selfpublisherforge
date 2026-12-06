"""P-07 / roadmap P-19: the embeddable review widget.

Public surface (``/api/v1/public/reviews``): opt-in only, sanitised fields
only, unknown/malformed/disabled token -> 404, rate limited by IP, output
escaped so review text can never become markup. Author side
(``/api/v1/reviews/widgets``): org-scoped CRUD.

Every test here fails on main: the public router had no routes (all 404) and
``/reviews/widgets`` did not exist.
"""

from __future__ import annotations

import json
import re
import secrets
import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import get_settings
from app.database import get_db
from tests.p07.conftest import API, PUBLIC, seed_book, seed_review

pytestmark = pytest.mark.asyncio


async def _create_widget(client, tenant, book_id, **kw):
    resp = await client.post(f"{API}/widgets", json={"book_id": str(book_id), **kw}, headers=tenant.headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _publish(client, tenant, review_id, value=True):
    resp = await client.patch(f"{API}/{review_id}", json={"widget_published": value}, headers=tenant.headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _embedded_data(script: str) -> dict:
    match = re.search(r"var DATA = (\{.*?\});\n", script)
    assert match, script[:300]
    return json.loads(match.group(1))


# ---------------------------------------------------------------------------
# 404s: unknown, malformed, not opted in
# ---------------------------------------------------------------------------


async def test_unknown_and_malformed_tokens_are_404(client, org_a, book_a):
    # Positive control first, so the 404s below mean "unknown token", not "no route".
    widget = await _create_widget(client, org_a, book_a)
    assert (await client.get(f"{PUBLIC}/widgets/{widget['public_token']}")).status_code == 200
    assert (await client.get(f"{PUBLIC}/widgets/{widget['public_token']}.js")).status_code == 200

    unknown = secrets.token_urlsafe(32)
    for path in (
        f"{PUBLIC}/widgets/{unknown}",
        f"{PUBLIC}/widgets/{unknown}.js",
        f"{PUBLIC}/widgets/short",
        f"{PUBLIC}/widgets/{'x' * 80}.js",
        f"{PUBLIC}/widgets/{uuid.uuid4()}",
    ):
        resp = await client.get(path)
        assert resp.status_code == 404, path


async def test_book_must_be_opted_in(client, db_session, org_a, book_a):
    review = await seed_review(db_session, org_a.org_id, book_a, body="Lovely")
    await _publish(client, org_a, review.id)

    # Published review, but the widget is disabled: not opted in -> 404.
    widget = await _create_widget(client, org_a, book_a, enabled=False)
    token = widget["public_token"]
    assert (await client.get(f"{PUBLIC}/widgets/{token}")).status_code == 404
    assert (await client.get(f"{PUBLIC}/widgets/{token}.js")).status_code == 404

    resp = await client.patch(f"{API}/widgets/{widget['id']}", json={"enabled": True}, headers=org_a.headers)
    assert resp.status_code == 200
    data = (await client.get(f"{PUBLIC}/widgets/{token}")).json()
    assert [r["body"] for r in data["reviews"]] == ["Lovely"]

    # Deleting the widget withdraws the opt-in.
    assert (await client.delete(f"{API}/widgets/{widget['id']}", headers=org_a.headers)).status_code == 204
    assert (await client.get(f"{PUBLIC}/widgets/{token}")).status_code == 404


async def test_only_published_reviews_of_that_book_are_served(client, db_session, org_a, book_a):
    other_book = await seed_book(db_session, org_a.org_id, "Another of A's books")
    published = await seed_review(db_session, org_a.org_id, book_a, body="PUBLISHED-TEXT", star_rating=5.0)
    await seed_review(db_session, org_a.org_id, book_a, body="UNPUBLISHED-TEXT", star_rating=1.0)
    other = await seed_review(db_session, org_a.org_id, other_book, body="OTHER-BOOK-TEXT")
    await _publish(client, org_a, published.id)
    await _publish(client, org_a, other.id)
    widget = await _create_widget(client, org_a, book_a)

    text = (await client.get(f"{PUBLIC}/widgets/{widget['public_token']}")).text
    assert "PUBLISHED-TEXT" in text
    assert "UNPUBLISHED-TEXT" not in text
    assert "OTHER-BOOK-TEXT" not in text

    # Un-publishing removes it again.
    await _publish(client, org_a, published.id, value=False)
    data = (await client.get(f"{PUBLIC}/widgets/{widget['public_token']}")).json()
    assert data["reviews"] == [] and data["review_count"] == 0 and data["average_rating"] is None


async def test_competitor_reviews_cannot_be_published(client, db_session, org_a, book_a):
    review = await seed_review(db_session, org_a.org_id, book_a, is_competitor=True)
    resp = await client.patch(f"{API}/{review.id}", json={"widget_published": True}, headers=org_a.headers)
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Data exposure
# ---------------------------------------------------------------------------


async def test_public_payload_carries_only_sanitised_fields(client, db_session, org_a, book_a):
    review = await seed_review(
        db_session,
        org_a.org_id,
        book_a,
        body="Great pacing",
        title="Five stars",
        reviewer_name="Jane Reader",
        reviewer_profile_url="https://store.example/profile/secret-profile",
        source_review_id="STORE-ID-12345",
        verified_purchase=True,
        star_rating=5.0,
    )
    await _publish(client, org_a, review.id)
    widget = await _create_widget(client, org_a, book_a, title="What readers say")

    resp = await client.get(f"{PUBLIC}/widgets/{widget['public_token']}")
    assert resp.status_code == 200
    data = resp.json()
    assert set(data) == {"title", "book_title", "average_rating", "review_count", "reviews"}
    assert set(data["reviews"][0]) == {
        "rating",
        "title",
        "body",
        "reviewer_name",
        "date",
        "source",
        "verified_purchase",
    }
    assert data["title"] == "What readers say"
    assert data["book_title"] == "Org A's Novel"
    assert data["reviews"][0]["reviewer_name"] == "Jane Reader"
    body = resp.text
    for secret in (
        str(org_a.org_id),
        str(book_a),
        str(review.id),
        widget["id"],
        org_a.user.email,
        "secret-profile",
        "STORE-ID-12345",
        "org_id",
        "book_id",
    ):
        assert secret not in body, secret

    script = (await client.get(f"{PUBLIC}/widgets/{widget['public_token']}.js")).text
    for secret in (str(org_a.org_id), str(book_a), str(review.id), org_a.user.email, "STORE-ID-12345"):
        assert secret not in script, secret

    # The author can hide reviewer names.
    await client.patch(f"{API}/widgets/{widget['id']}", json={"show_reviewer_name": False}, headers=org_a.headers)
    data = (await client.get(f"{PUBLIC}/widgets/{widget['public_token']}")).json()
    assert data["reviews"][0]["reviewer_name"] is None
    assert "Jane Reader" not in (await client.get(f"{PUBLIC}/widgets/{widget['public_token']}.js")).text


async def test_max_reviews_caps_the_list_newest_first(client, db_session, org_a, book_a):
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    for i in range(4):
        r = await seed_review(db_session, org_a.org_id, book_a, body=f"review-{i}", review_date=now - timedelta(days=i))
        await _publish(client, org_a, r.id)
    widget = await _create_widget(client, org_a, book_a, max_reviews=2)
    data = (await client.get(f"{PUBLIC}/widgets/{widget['public_token']}")).json()
    assert [r["body"] for r in data["reviews"]] == ["review-0", "review-1"]
    assert data["review_count"] == 4  # the average covers every published review


# ---------------------------------------------------------------------------
# XSS
# ---------------------------------------------------------------------------


async def test_script_escapes_review_markup(client, db_session, org_a, book_a):
    hostile = '</script><script>alert("x")</script><img src=x onerror=alert(1)> & \u2028'
    review = await seed_review(db_session, org_a.org_id, book_a, body=hostile, title="<b>bold</b>", reviewer_name="<i>")
    await _publish(client, org_a, review.id)
    widget = await _create_widget(client, org_a, book_a, title="<svg onload=alert(1)>")

    resp = await client.get(f"{PUBLIC}/widgets/{widget['public_token']}.js")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/javascript")
    script = resp.text
    for raw in ("</script", "<script", "<img", "<svg", "<b>", "<i>", "\u2028"):
        assert raw not in script, raw
    assert "\\u003c/script\\u003e" in script
    # Rendering only ever assigns text, never HTML.
    assert "textContent" in script
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in script, sink
    # The escaped JSON still decodes to the exact text, which is then shown literally.
    data = _embedded_data(script)
    assert data["reviews"][0]["body"] == hostile.strip()
    assert data["reviews"][0]["title"] == "<b>bold</b>"
    assert data["title"] == "<svg onload=alert(1)>"


# ---------------------------------------------------------------------------
# Embedding headers
# ---------------------------------------------------------------------------


async def test_cors_and_cache_headers_for_embedding(client, db_session, org_a, book_a):
    widget = await _create_widget(client, org_a, book_a)
    origin = {"Origin": "https://some-author-site.example"}
    for path in (f"{PUBLIC}/widgets/{widget['public_token']}", f"{PUBLIC}/widgets/{widget['public_token']}.js"):
        resp = await client.get(path, headers=origin)
        assert resp.status_code == 200
        assert resp.headers["access-control-allow-origin"] == "*"
        assert resp.headers["cache-control"] == "public, max-age=300"
        assert resp.headers["x-content-type-options"] == "nosniff"


# ---------------------------------------------------------------------------
# Rate limit (the P-00 rule for this prefix, keyed by IP)
# ---------------------------------------------------------------------------


class _MemoryLimiter:
    """Sliding-window stand-in for Redis: same check() contract."""

    def __init__(self):
        self.hits: dict[str, int] = {}

    async def check(self, key, limit, window):
        from app.core.rate_limiter import RateLimitResult

        self.hits[key] = self.hits.get(key, 0) + 1
        count = self.hits[key]
        return RateLimitResult(
            allowed=count <= limit,
            limit=limit,
            remaining=max(0, limit - count),
            reset_at=0,
            retry_after=None if count <= limit else window,
        )

    async def check_request(self, *a, **k):  # pragma: no cover - not used by the middleware path
        raise AssertionError


async def test_public_widget_is_rate_limited_per_ip(db_session, org_a, client, book_a, monkeypatch):
    from app.core.rate_limit import RateLimitMiddleware, RuleSet
    from app.main import create_app

    widget = await _create_widget(client, org_a, book_a)
    url = f"{PUBLIC}/widgets/{widget['public_token']}.js"

    monkeypatch.setattr(get_settings(), "PUBLIC_WIDGET_RATE_LIMIT", "3/60")
    app = create_app()

    async def _db():
        yield db_session

    app.dependency_overrides[get_db] = _db
    limited = RateLimitMiddleware(app, limiter=_MemoryLimiter(), enabled=True, trusted_proxy_hops=0, rules=RuleSet())

    async with AsyncClient(
        transport=ASGITransport(app=limited, client=("203.0.113.7", 1234)), base_url="http://t"
    ) as c:
        codes = [(await c.get(url)).status_code for _ in range(4)]
        # A bearer token does not move the caller to a per-user bucket.
        with_token = await c.get(url, headers=org_a.headers)
        unknown = await c.get(f"{PUBLIC}/widgets/{secrets.token_urlsafe(32)}")
    assert codes == [200, 200, 200, 429]
    assert with_token.status_code == 429
    assert unknown.status_code == 429  # token guessing shares the same budget
    assert "retry-after" in with_token.headers

    async with AsyncClient(transport=ASGITransport(app=limited, client=("198.51.100.9", 1)), base_url="http://t") as c:
        assert (await c.get(url)).status_code == 200


# ---------------------------------------------------------------------------
# Author side: org scoping, uniqueness, token rotation
# ---------------------------------------------------------------------------


async def test_author_endpoints_are_org_scoped(client, org_a, org_b, book_a, book_b):
    # Org B cannot opt org A's book in.
    resp = await client.post(f"{API}/widgets", json={"book_id": str(book_a)}, headers=org_b.headers)
    assert resp.status_code == 404

    widget = await _create_widget(client, org_a, book_a)
    assert (await client.get(f"{API}/widgets", headers=org_b.headers)).json() == []
    listed = (await client.get(f"{API}/widgets", headers=org_a.headers)).json()
    assert [w["id"] for w in listed] == [widget["id"]]
    assert listed[0]["script_path"] == f"{PUBLIC}/widgets/{widget['public_token']}.js"

    assert (
        await client.patch(f"{API}/widgets/{widget['id']}", json={"enabled": False}, headers=org_b.headers)
    ).status_code == 404
    assert (await client.delete(f"{API}/widgets/{widget['id']}", headers=org_b.headers)).status_code == 404
    still = (await client.get(f"{API}/widgets", headers=org_a.headers)).json()
    assert still[0]["enabled"] is True


async def test_one_widget_per_book_and_tokens_are_unguessable(client, org_a, book_a):
    widget = await _create_widget(client, org_a, book_a)
    assert len(widget["public_token"]) >= 40
    assert widget["public_token"] != widget["id"]
    dup = await client.post(f"{API}/widgets", json={"book_id": str(book_a)}, headers=org_a.headers)
    assert dup.status_code == 409


async def test_rotating_the_token_revokes_the_old_url(client, org_a, book_a):
    widget = await _create_widget(client, org_a, book_a)
    old = widget["public_token"]
    resp = await client.patch(f"{API}/widgets/{widget['id']}", json={"rotate_token": True}, headers=org_a.headers)
    new = resp.json()["public_token"]
    assert new != old
    assert (await client.get(f"{PUBLIC}/widgets/{old}")).status_code == 404
    assert (await client.get(f"{PUBLIC}/widgets/{new}")).status_code == 200


async def test_widget_changes_are_audited(client, db_session, org_a, book_a):
    from sqlalchemy import select

    from app.models.platform import PlatformAuditLog

    widget = await _create_widget(client, org_a, book_a)
    await client.delete(f"{API}/widgets/{widget['id']}", headers=org_a.headers)
    actions = (await db_session.execute(select(PlatformAuditLog.action))).scalars().all()
    assert "reviews.widget.create" in actions and "reviews.widget.delete" in actions
