"""P-14 Cover design: SSRF, route shadowing, editor save, A/B tests, tenancy.

Every test here fails on main (da8ab1f / 6ad3ec5):

* the analyzer fetched any URL with ``httpx`` (follow_redirects=True), so the
  metadata address and a redirect to it were requested (CodeQL #5);
* ``GET /covers/{cover_id}`` was declared before ``/competitor-analysis`` and
  ``/ab-tests`` and answered 422 for them;
* the editor-state save mutated a JSONB dict in place, which SQLAlchemy does
  not track, so nothing was written;
* every A/B function imported a ``CoverABTest`` that does not exist (500);
* ``PATCH /covers/{id}`` accepted any attribute (org_id, image_url ...);
* duplicate / set-active routes did not exist; export returned a made-up URL;
* the competitor analysis routes had no authentication.

DNS is faked by patching ``safe_fetch._resolve`` and HTTP by respx, so no test
touches the network.
"""

from __future__ import annotations

import io
import uuid
from unittest.mock import patch

import httpx
import pytest
import respx
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import safe_fetch
from app.core.tenant import tenant_bypass

pytestmark = pytest.mark.asyncio

API = "/api/v1/covers"
PUBLIC_IP = "93.184.216.34"
METADATA = "http://169.254.169.254/latest/meta-data/iam/security-credentials/"


def _png(colour: tuple[int, int, int] = (200, 30, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 60), colour).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def dns(monkeypatch):
    table: dict[str, list[str]] = {}

    async def fake_resolve(host: str, port: int) -> list[str]:
        if host not in table:
            raise OSError(f"no such host {host}")
        return table[host]

    monkeypatch.setattr(safe_fetch, "_resolve", fake_resolve)
    return table


async def _seed_cover(db: AsyncSession, org_id: uuid.UUID, **kw):
    from app.modules.cover_design.models import Cover

    with tenant_bypass("pytest: seed a cover"):
        cover = Cover(
            id=uuid.uuid4(),
            org_id=org_id,
            book_id=kw.pop("book_id", None),
            title=kw.pop("title", "A's cover"),
            author_name="Author A",
            genre="thriller",
            status="completed",
            platform="amazon-kdp",
            image_url=kw.pop("image_url", "https://cdn.example/a.png"),
            metadata_json=kw.pop("metadata_json", {"mood": "dark"}),
            **kw,
        )
        db.add(cover)
        await db.flush()
        await db.commit()
    return cover


async def _reload_cover(db: AsyncSession, cover_id: uuid.UUID):
    from app.modules.cover_design.models import Cover

    stmt = select(Cover).where(Cover.id == cover_id).execution_options(populate_existing=True)
    with tenant_bypass("pytest: read back"):
        return (await db.execute(stmt)).scalar_one()


# ---------------------------------------------------------------------------
# SSRF (CodeQL #5)
# ---------------------------------------------------------------------------


async def test_analyzer_refuses_cloud_metadata_address(client: AsyncClient, org_a):
    with respx.mock(assert_all_called=False) as mock:
        metadata = mock.get(url__startswith="http://169.254.169.254/").respond(200, content=_png())
        r = await client.post(
            f"{API}/analyze-competitors",
            json={"genre": "thriller", "niche_keywords": ["noir"], "competitor_image_urls": [METADATA]},
            headers=org_a.headers,
        )
    assert r.status_code == 200
    assert not metadata.called, "the metadata address must never be requested"
    analysis = r.json()["data"]["analyses"][0]
    assert analysis["dominant_colors"] == []
    assert "failed" in analysis["overall_mood"]
    assert analysis["effectiveness_score"] is None  # no made-up 0.0 score


async def test_analyzer_refuses_redirect_to_private_address(client: AsyncClient, org_a, dns):
    dns["cdn.example"] = [PUBLIC_IP]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"http://{PUBLIC_IP}/cover.png").respond(302, headers={"Location": METADATA})
        mock.get("http://cdn.example/cover.png").respond(302, headers={"Location": METADATA})
        metadata = mock.get(url__startswith="http://169.254.169.254/").respond(200, content=_png())
        r = await client.post(
            f"{API}/analyze-competitors",
            json={
                "genre": "thriller",
                "niche_keywords": ["noir"],
                "competitor_image_urls": ["http://cdn.example/cover.png"],
            },
            headers=org_a.headers,
        )
    assert r.status_code == 200
    assert not metadata.called, "a redirect hop to the metadata address must be refused"
    assert r.json()["data"]["analyses"][0]["dominant_colors"] == []


async def test_analyzer_still_analyses_a_public_image(client: AsyncClient, org_a, dns):
    dns["cdn.example"] = [PUBLIC_IP]
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(f"http://{PUBLIC_IP}/cover.png").respond(
            200, content=_png((10, 20, 200)), headers={"Content-Type": "image/png"}
        )
        r = await client.post(
            f"{API}/analyze-competitors",
            json={
                "genre": "thriller",
                "niche_keywords": ["noir"],
                "competitor_image_urls": ["http://cdn.example/cover.png"],
            },
            headers=org_a.headers,
        )
    assert r.status_code == 200
    assert route.called
    assert route.calls.last.request.headers["host"] == "cdn.example"
    analysis = r.json()["data"]["analyses"][0]
    assert analysis["dominant_colors"], "a public image is still analysed"
    # Vision-model fields stay unavailable rather than invented.
    assert analysis["text_placement"] is None
    assert analysis["font_style"] is None
    assert analysis["imagery_style"] is None


async def test_export_refuses_private_image_url(client: AsyncClient, db_session, org_a):
    cover = await _seed_cover(db_session, org_a.org_id, image_url=METADATA)
    with respx.mock(assert_all_called=False) as mock:
        metadata = mock.get(url__startswith="http://169.254.169.254/").respond(200, content=_png())
        r = await client.post(f"{API}/{cover.id}/export", json={"format": "png"}, headers=org_a.headers)
    assert not metadata.called
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "IMAGE_DOWNLOAD_FAILED"


async def test_export_returns_a_real_file(client: AsyncClient, db_session, org_a, dns):
    dns["cdn.example"] = [PUBLIC_IP]
    cover = await _seed_cover(db_session, org_a.org_id, image_url="https://cdn.example/a.png")
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"https://{PUBLIC_IP}/a.png").respond(200, content=_png())
        r = await client.post(f"{API}/{cover.id}/export", json={"format": "jpg"}, headers=org_a.headers)
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert "attachment" in r.headers["content-disposition"]
    assert Image.open(io.BytesIO(r.content)).format == "JPEG"


async def test_export_psd_is_refused_not_faked(client: AsyncClient, db_session, org_a):
    cover = await _seed_cover(db_session, org_a.org_id)
    r = await client.post(f"{API}/{cover.id}/export", json={"format": "psd"}, headers=org_a.headers)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "UNSUPPORTED_FORMAT"


async def test_competitor_analysis_requires_auth(client: AsyncClient):
    r = await client.post(f"{API}/analyze-competitors", json={"genre": "thriller", "niche_keywords": ["noir"]})
    assert r.status_code == 401
    r = await client.get(f"{API}/competitor-analysis", params={"genre": "thriller"})
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# Route shadowing
# ---------------------------------------------------------------------------


def test_static_cover_paths_are_declared_before_cover_id():
    from app.main import create_app
    from app.modules.cover_design.router import router

    # Starlette tries an included router's routes in declaration order.
    order = [(r.path, m) for r in router.routes for m in sorted(getattr(r, "methods", None) or [])]
    cover_id_get = order.index(("/covers/{cover_id}", "GET"))
    for static in ("/competitor-analysis", "/ab-tests", "/templates"):
        assert order.index((f"/covers{static}", "GET")) < cover_id_get, static
    paths = create_app().openapi()["paths"]
    assert "get" in paths[f"{API}/competitor-analysis"]
    assert "get" in paths[f"{API}/ab-tests"]


async def test_competitor_analysis_and_ab_tests_are_reachable(client: AsyncClient, org_a):
    r = await client.get(f"{API}/competitor-analysis", params={"genre": "romance"}, headers=org_a.headers)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["genre"] == "romance"
    r = await client.get(f"{API}/ab-tests", headers=org_a.headers)
    assert r.status_code == 200, r.text
    assert r.json()["data"] == []


# ---------------------------------------------------------------------------
# Editor save, metadata update, duplicate, active cover, failed generation
# ---------------------------------------------------------------------------


async def test_editor_save_persists(client: AsyncClient, db_session, org_a):
    cover = await _seed_cover(db_session, org_a.org_id)
    state = {
        "layers": [{"id": "text-1", "type": "text", "properties": {"text": "Title"}}],
        "canvas_dimensions": {"width": 1600, "height": 2400},
        "custom_data": {"background": {"type": "color", "value": "#112233"}},
    }
    r = await client.patch(f"{API}/{cover.id}/editor-state", json={"editor_state": state}, headers=org_a.headers)
    assert r.status_code == 200, r.text

    row = await _reload_cover(db_session, cover.id)
    saved = row.metadata_json["editor_state"]
    assert saved["layers"][0]["id"] == "text-1"
    assert saved["custom_data"]["background"]["value"] == "#112233"
    assert row.metadata_json["mood"] == "dark"  # other metadata kept

    r = await client.get(f"{API}/{cover.id}", headers=org_a.headers)
    assert r.json()["data"]["metadata"]["editor_state"]["layers"][0]["id"] == "text-1"


async def test_patch_cover_only_edits_safe_fields(client: AsyncClient, db_session, org_a, org_b):
    cover = await _seed_cover(db_session, org_a.org_id)
    for field, value in (("org_id", str(org_b.org_id)), ("image_url", METADATA), ("status", "failed")):
        r = await client.patch(f"{API}/{cover.id}", json={field: value}, headers=org_a.headers)
        assert r.status_code == 422, (field, r.text)
    r = await client.patch(f"{API}/{cover.id}", json={"title": "Renamed"}, headers=org_a.headers)
    assert r.status_code == 200
    row = await _reload_cover(db_session, cover.id)
    assert (row.title, row.org_id, row.image_url) == ("Renamed", org_a.org_id, "https://cdn.example/a.png")


async def test_duplicate_cover(client: AsyncClient, db_session, org_a):
    cover = await _seed_cover(db_session, org_a.org_id)
    r = await client.post(f"{API}/{cover.id}/duplicate", json={"title": "Copy"}, headers=org_a.headers)
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["id"] != str(cover.id)
    assert data["title"] == "Copy"
    assert data["parent_cover_id"] == str(cover.id)
    assert data["image_url"] == cover.image_url


async def test_set_active_cover(client: AsyncClient, db_session, org_a):
    book_id = uuid.uuid4()
    first = await _seed_cover(db_session, org_a.org_id, book_id=book_id, is_active=True)
    second = await _seed_cover(db_session, org_a.org_id, book_id=book_id)
    r = await client.post(f"{API}/book/{book_id}/active", json={"cover_id": str(second.id)}, headers=org_a.headers)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["is_active"] is True
    assert (await _reload_cover(db_session, first.id)).is_active is False
    assert (await _reload_cover(db_session, second.id)).is_active is True


async def test_generation_without_an_image_is_failed_not_completed(client: AsyncClient, org_a):
    async def _no_key(prompt, dimensions=None, platform=None):
        return {"image_url": None, "prompt_used": prompt, "status": "error", "error": "OPENAI_API_KEY not set"}

    with patch("app.modules.cover_design.service.generate_cover_image", side_effect=_no_key):
        r = await client.post(
            f"{API}/generate",
            json={"title": "T", "author_name": "A", "genre": "thriller"},
            headers=org_a.headers,
        )
    assert r.status_code == 201
    assert r.json()["data"]["status"] == "failed"


# ---------------------------------------------------------------------------
# A/B tests (cover_ab_tests)
# ---------------------------------------------------------------------------


async def test_ab_test_lifecycle(client: AsyncClient, db_session, org_a):
    a = await _seed_cover(db_session, org_a.org_id, title="A")
    b = await _seed_cover(db_session, org_a.org_id, title="B")

    r = await client.post(
        f"{API}/ab-tests", json={"name": "Which?", "cover_ids": [str(a.id), str(b.id)]}, headers=org_a.headers
    )
    assert r.status_code == 201, r.text
    test = r.json()["data"]
    assert test["status"] == "active" and test["total_votes"] == 0
    test_id = test["id"]

    r = await client.get(f"{API}/ab-tests", headers=org_a.headers)
    assert [t["id"] for t in r.json()["data"]] == [test_id]

    # Public vote: no auth header. It runs under the tenant guard's bypass.
    r = await client.post(f"{API}/ab-tests/{test_id}/vote", json={"cover_id": str(b.id), "voter_fingerprint": "x"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["votes_by_cover"] == {str(a.id): 0, str(b.id): 1}
    again = await client.post(f"{API}/ab-tests/{test_id}/vote", json={"cover_id": str(a.id), "voter_fingerprint": "x"})
    assert again.json()["data"]["success"] is False  # one vote per fingerprint
    legacy = await client.post(f"{API}/ab-tests/{test_id}/vote", json={"choice": "a"})
    assert legacy.json()["data"]["votes_by_cover"][str(a.id)] == 1

    r = await client.get(f"{API}/ab-tests/{test_id}", headers=org_a.headers)
    assert r.status_code == 200, r.text
    detail = r.json()["data"]
    assert detail["test"]["total_votes"] == 2
    assert {c["id"] for c in detail["covers"]} == {str(a.id), str(b.id)}

    r = await client.patch(f"{API}/ab-tests/{test_id}/end", json={"winner_cover_id": str(b.id)}, headers=org_a.headers)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "ended"
    assert r.json()["data"]["winner_cover_id"] == str(b.id)
    r = await client.post(f"{API}/ab-tests/{test_id}/vote", json={"cover_id": str(a.id)})
    assert r.status_code == 410
    detail = (await client.get(f"{API}/ab-tests/{test_id}", headers=org_a.headers)).json()["data"]
    assert detail["winner"]["id"] == str(b.id)


async def test_vote_for_a_cover_outside_the_test_is_refused(client: AsyncClient, db_session, org_a):
    a = await _seed_cover(db_session, org_a.org_id)
    b = await _seed_cover(db_session, org_a.org_id)
    test_id = (
        await client.post(
            f"{API}/ab-tests", json={"name": "t", "cover_ids": [str(a.id), str(b.id)]}, headers=org_a.headers
        )
    ).json()["data"]["id"]
    r = await client.post(f"{API}/ab-tests/{test_id}/vote", json={"cover_id": str(uuid.uuid4())})
    assert r.status_code == 400
    assert (await client.post(f"{API}/ab-tests/{uuid.uuid4()}/vote", json={"choice": "a"})).status_code == 404


async def test_public_vote_page_by_share_token(client: AsyncClient, db_session, org_a):
    """The /vote/{token} page's two routes: no auth, no org data, one vote per fingerprint."""
    a = await _seed_cover(db_session, org_a.org_id, title="Dark")
    b = await _seed_cover(db_session, org_a.org_id, title="Light")
    created = (
        await client.post(
            f"{API}/ab-tests", json={"name": "Pick one", "cover_ids": [str(a.id), str(b.id)]}, headers=org_a.headers
        )
    ).json()["data"]
    token, test_id = created["share_token"], created["id"]

    r = await client.get(f"{API}/vote/{token}")  # no auth header
    assert r.status_code == 200, r.text
    page = r.json()["data"]
    assert page["name"] == "Pick one" and page["status"] == "active"
    assert [c["title"] for c in page["covers"]] == ["Dark", "Light"]
    assert "org_id" not in r.text and "prompt_used" not in r.text

    r = await client.post(f"{API}/vote/{token}", json={"cover_id": str(b.id), "voter_fingerprint": "browser-1"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["success"] is True
    assert r.json()["data"]["votes_by_cover"] == {str(a.id): 0, str(b.id): 1}
    r = await client.post(f"{API}/vote/{token}", json={"cover_id": str(a.id), "voter_fingerprint": "browser-1"})
    assert r.json()["data"]["success"] is False
    assert r.json()["data"]["votes_by_cover"] == {str(a.id): 0, str(b.id): 1}

    assert (await client.get(f"{API}/vote/no-such-token-123")).status_code == 404
    assert (await client.post(f"{API}/vote/no-such-token-123", json={"cover_id": str(a.id)})).status_code == 404

    await client.patch(f"{API}/ab-tests/{test_id}/end", json={}, headers=org_a.headers)
    assert (await client.get(f"{API}/vote/{token}")).json()["data"]["status"] == "ended"
    r = await client.post(f"{API}/vote/{token}", json={"cover_id": str(a.id), "voter_fingerprint": "browser-2"})
    assert r.status_code == 410
    assert r.json()["error"]["code"] == "AB_TEST_CLOSED"


# ---------------------------------------------------------------------------
# Two-org negatives
# ---------------------------------------------------------------------------


async def test_org_b_cannot_touch_org_a_covers(client: AsyncClient, db_session, org_a, org_b):
    book_id = uuid.uuid4()
    cover = await _seed_cover(db_session, org_a.org_id, book_id=book_id)
    h = org_b.headers
    base = f"{API}/{cover.id}"
    assert (await client.get(base, headers=h)).status_code == 404
    assert (await client.patch(base, json={"title": "hijacked"}, headers=h)).status_code == 404
    assert (await client.patch(f"{base}/editor-state", json={"editor_state": {}}, headers=h)).status_code == 404
    assert (await client.post(f"{base}/duplicate", json={}, headers=h)).status_code == 404
    assert (await client.post(f"{base}/export", json={"format": "png"}, headers=h)).status_code == 404
    r = await client.post(f"{API}/book/{book_id}/active", json={"cover_id": str(cover.id)}, headers=h)
    assert r.status_code == 404
    assert (await client.delete(base, headers=h)).status_code == 404
    assert (await client.get(f"{API}/book/{book_id}", headers=h)).json()["data"] == []

    row = await _reload_cover(db_session, cover.id)
    assert (row.title, row.deleted_at, row.metadata_json) == ("A's cover", None, {"mood": "dark"})

    # Control: the same routes answer org A, so org B's 404s are isolation,
    # not missing routes.
    assert (await client.post(f"{base}/duplicate", json={}, headers=org_a.headers)).status_code == 201
    r = await client.post(f"{API}/book/{book_id}/active", json={"cover_id": str(cover.id)}, headers=org_a.headers)
    assert r.status_code == 200


async def test_org_b_cannot_see_or_end_org_a_ab_tests(client: AsyncClient, db_session, org_a, org_b):
    a = await _seed_cover(db_session, org_a.org_id)
    b = await _seed_cover(db_session, org_a.org_id)
    payload = {"name": "t", "cover_ids": [str(a.id), str(b.id)]}

    # org B cannot build a test out of org A's covers
    assert (await client.post(f"{API}/ab-tests", json=payload, headers=org_b.headers)).status_code == 404

    test_id = (await client.post(f"{API}/ab-tests", json=payload, headers=org_a.headers)).json()["data"]["id"]
    assert (await client.get(f"{API}/ab-tests/{test_id}", headers=org_b.headers)).status_code == 404
    assert (await client.get(f"{API}/ab-tests", headers=org_b.headers)).json()["data"] == []
    r = await client.patch(f"{API}/ab-tests/{test_id}/end", json={}, headers=org_b.headers)
    assert r.status_code == 404
    r = await client.get(f"{API}/ab-tests/{test_id}", headers=org_a.headers)
    assert r.json()["data"]["test"]["status"] == "active"


async def test_direct_download_helper_refuses_metadata():
    from app.modules.cover_design.analyzer import ImageDownloadError, _download_image

    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(url__startswith="http://169.254.169.254/").respond(200, content=_png())
        with pytest.raises(ImageDownloadError):
            await _download_image(METADATA)
    assert not route.called


async def test_non_2xx_image_is_a_download_error(dns):
    from app.modules.cover_design.analyzer import ImageDownloadError, _download_image

    dns["cdn.example"] = [PUBLIC_IP]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"http://{PUBLIC_IP}/missing.png").respond(404)
        with pytest.raises(ImageDownloadError):
            await _download_image("http://cdn.example/missing.png")


def test_httpx_is_not_used_directly_for_downloads():
    """Guard: no cover_design module opens its own httpx client."""
    import inspect

    from app.modules.cover_design import analyzer, export_service

    for mod in (analyzer, export_service):
        assert "httpx.AsyncClient(" not in inspect.getsource(mod), mod.__name__
    assert httpx  # imported for respx's sake
