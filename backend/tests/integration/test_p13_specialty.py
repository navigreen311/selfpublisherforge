"""P-13: specialty books generate and keep real images, scoped to the org.

What was true on main, and is pinned here:

* every illustration endpoint answered 503 unconditionally, even with an
  image provider configured;
* coloring "storage" logged the write and every read returned ``b""``;
* uploads saved a made-up path, photo "generation" returned a stub URL, and
  comic panel art answered "queued" with nothing queued;
* coloring batch jobs lived in a module dict, and their status ignored the org;
* provenance / series / batch-factory lookups had no explicit org filter.

No network: the DALL-E generator is replaced by a fake and S3 by an
in-memory bucket. Two-org negatives throughout.
"""

from __future__ import annotations

import io
import uuid

import pytest
from botocore.exceptions import ClientError
from PIL import Image, ImageDraw
from sqlalchemy import func, select

from app.models.content import ContentAsset
from app.modules.specialty.models.childrens import ChildrensBook, ChildrensBookCharacter, ChildrensBookPage
from app.modules.specialty.models.coloring import ColoringBook, ColoringBookPage
from app.modules.specialty.models.comic import Comic, ComicCharacter, ComicPage, ComicPanel
from app.modules.specialty.models.cookbook import Cookbook, CookbookChapter, Recipe
from app.modules.specialty.shared import asset_store, image_gen

API = "/api/v1"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeS3:
    """In-memory stand-in for the boto3 S3 client (put_object / get_object)."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    def put_object(self, *, Bucket, Key, Body, ContentType):  # noqa: N803 - boto3 names
        self.objects[Key] = (bytes(Body), ContentType)
        return {"ETag": "x"}

    def get_object(self, *, Bucket, Key):  # noqa: N803
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "nope"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key][0])}


def _line_art_png(size=(64, 48)) -> bytes:
    img = Image.new("L", size, 255)
    ImageDraw.Draw(img).rectangle([8, 8, size[0] - 8, size[1] - 8], outline=0, width=3)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def fake_s3(monkeypatch) -> FakeS3:
    s3 = FakeS3()
    monkeypatch.setattr(asset_store, "_client_override", s3)
    return s3


@pytest.fixture
def fake_images(monkeypatch):
    """A configured image provider: the DALL-E generator returns a URL, the download returns a PNG."""
    from app.modules.cover_design import generator

    prompts: list[str] = []

    async def fake_generate_cover_image(prompt, dimensions=None, **_kw):
        prompts.append(prompt)
        return {"status": "success", "image_url": "https://images.example/x.png", "prompt_used": prompt}

    async def fake_download(url):
        return _line_art_png(), "image/png"

    monkeypatch.setattr(image_gen, "_provider_enabled", lambda: True)
    monkeypatch.setattr(generator, "generate_cover_image", fake_generate_cover_image)
    monkeypatch.setattr(image_gen, "_download", fake_download)
    return prompts


@pytest.fixture
def no_image_provider(monkeypatch):
    """The generator's own answer when OPENAI_API_KEY is missing."""
    from app.modules.cover_design import generator

    async def not_configured(prompt, dimensions=None, **_kw):
        return {"status": "error", "image_url": None, "error": "OPENAI_API_KEY is not configured."}

    monkeypatch.setattr(image_gen, "_provider_enabled", lambda: True)
    monkeypatch.setattr(generator, "generate_cover_image", not_configured)


def _assert_error(resp, status: int, code: str) -> None:
    assert resp.status_code == status, resp.text
    assert resp.json()["error"]["code"] == code


async def _asset_count(db) -> int:
    from app.core.tenant import tenant_bypass

    with tenant_bypass("test counts every org's assets"):
        return (await db.execute(select(func.count()).select_from(ContentAsset))).scalar() or 0


# ---------------------------------------------------------------------------
# Seeds
# ---------------------------------------------------------------------------


async def _seed_childrens(db, org_id):
    book = ChildrensBook(
        id=uuid.uuid4(),
        org_id=org_id,
        title="Bramble's Day",
        author="A. Author",
        age_range="preschool",
        page_count=24,
        trim_size="8.5x8.5",
        illustration_style="watercolor",
        color_palette="bright",
        story_mode="ai_generated",
        fear_intensity="none",
        status="draft",
    )
    page = ChildrensBookPage(
        id=uuid.uuid4(), book_id=book.id, page_number=1, illustration_prompt="Bramble the hedgehog in a meadow"
    )
    char = ChildrensBookCharacter(id=uuid.uuid4(), book_id=book.id, name="Bramble", description="a small hedgehog")
    db.add_all([book, page, char])
    await db.commit()
    return book, page, char


async def _seed_coloring(db, org_id):
    book = ColoringBook(id=uuid.uuid4(), org_id=org_id, title="Ocean Calm")
    page = ColoringBookPage(id=uuid.uuid4(), book_id=book.id, page_number=1, illustration_prompt="waves")
    db.add_all([book, page])
    await db.commit()
    return book, page


async def _seed_comic(db, org_id):
    comic = Comic(id=uuid.uuid4(), org_id=org_id, title="Night Fox", premise="A fox guards the city.")
    page = ComicPage(id=uuid.uuid4(), comic_id=comic.id, page_number=1)
    panel = ComicPanel(id=uuid.uuid4(), page_id=page.id, panel_order=1, description="The fox on a rooftop")
    char = ComicCharacter(id=uuid.uuid4(), comic_id=comic.id, name="Fox", description="a red fox in a cape")
    db.add_all([comic, page, panel, char])
    await db.commit()
    return comic, page, panel, char


async def _seed_recipe(db, org_id, ingredients):
    cookbook = Cookbook(
        id=uuid.uuid4(),
        org_id=org_id,
        title="Kitchen",
        cookbook_type="general",
        chapter_organization="by_course",
        recipe_layout="classic",
        illustration_method="ai_generated",
        interior_type="full_color",
        page_count=100,
        trim_size="8x10",
        include_nutrition=True,
        include_meal_plans=False,
        include_shopping_lists=False,
        include_index=False,
        include_conversion_charts=False,
        status="draft",
    )
    chapter = CookbookChapter(
        id=uuid.uuid4(), cookbook_id=cookbook.id, title="Bakes", chapter_type="recipes", chapter_order=1
    )
    recipe = Recipe(
        id=uuid.uuid4(),
        chapter_id=chapter.id,
        title="Shortbread",
        recipe_order=1,
        difficulty="easy",
        scaling_factor=1.0,
        servings="4",
        ingredients=ingredients,
    )
    db.add_all([cookbook, chapter, recipe])
    await db.commit()
    return cookbook, recipe


# ---------------------------------------------------------------------------
# Illustrations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_illustration_is_generated_stored_and_served_to_its_org_only(
    client, db_session, org_a, org_b, fake_s3, fake_images
):
    book, page, _ = await _seed_childrens(db_session, org_a.org_id)

    resp = await client.post(
        f"{API}/specialty/childrens-books/{book.id}/pages/{page.id}/generate-illustration",
        json={},
        headers=org_a.headers,
    )

    assert resp.status_code in (200, 201), resp.text
    data = resp.json()["data"]
    assert data["image_url"].startswith(f"{API}/specialty/assets/")
    assert "Bramble the hedgehog" in fake_images[0]
    assert data["provenance"]["model"] == "dall-e-3"
    assert len(fake_s3.objects) == 1
    key = next(iter(fake_s3.objects))
    assert key.startswith(f"orgs/{org_a.org_id}/specialty/childrens/{book.id}/pages/{page.id}/")

    await db_session.refresh(page)
    stored = page
    assert stored.illustration_url == data["image_url"]

    content = await client.get(data["image_url"], headers=org_a.headers)
    assert content.status_code == 200
    assert content.content == _line_art_png()
    assert content.headers["content-type"] == "image/png"

    other = await client.get(data["image_url"], headers=org_b.headers)
    assert other.status_code == 404

    prov_a = await client.get(f"{API}/specialty/childrens/{book.id}/provenance", headers=org_a.headers)
    prov_b = await client.get(f"{API}/specialty/childrens/{book.id}/provenance", headers=org_b.headers)
    assert len(prov_a.json()["data"]["records"]) == 1
    assert prov_b.json()["data"]["records"] == []


@pytest.mark.asyncio
async def test_illustration_without_provider_is_503_and_saves_nothing(
    client, db_session, org_a, fake_s3, no_image_provider
):
    book, page, _ = await _seed_childrens(db_session, org_a.org_id)

    resp = await client.post(
        f"{API}/specialty/childrens-books/{book.id}/pages/{page.id}/generate-illustration",
        json={},
        headers=org_a.headers,
    )

    _assert_error(resp, 503, "IMAGE_GENERATION_NOT_CONFIGURED")
    assert "OPENAI_API_KEY" in resp.json()["error"]["message"]
    assert fake_s3.objects == {}
    assert await _asset_count(db_session) == 0
    await db_session.refresh(page)
    stored = page
    assert stored.illustration_url is None


@pytest.mark.asyncio
async def test_illustration_with_provider_but_no_storage_is_503(client, db_session, org_a, fake_images, monkeypatch):
    monkeypatch.setattr(asset_store, "_client_override", None)
    monkeypatch.setattr(asset_store, "_storage_configured", lambda: False)
    book, page, _ = await _seed_childrens(db_session, org_a.org_id)

    resp = await client.post(
        f"{API}/specialty/childrens-books/{book.id}/pages/{page.id}/generate-illustration",
        json={},
        headers=org_a.headers,
    )

    _assert_error(resp, 503, "STORAGE_NOT_CONFIGURED")


@pytest.mark.asyncio
async def test_childrens_character_references_are_four_stored_images(
    client, db_session, org_a, org_b, fake_s3, fake_images
):
    book, _, char = await _seed_childrens(db_session, org_a.org_id)
    url = f"{API}/specialty/childrens-books/{book.id}/characters/{char.id}/generate-references"

    assert (await client.post(url, headers=org_b.headers)).status_code == 404
    resp = await client.post(url, headers=org_a.headers)

    assert resp.status_code in (200, 201), resp.text
    refs = resp.json()["data"]["reference_images"]
    assert len(refs) == 4 and len(set(refs)) == 4
    assert all(r.startswith(f"{API}/specialty/assets/") for r in refs)
    assert len(fake_s3.objects) == 4


@pytest.mark.asyncio
async def test_comic_character_references_and_panel_art_are_stored(
    client, db_session, org_a, org_b, fake_s3, fake_images
):
    comic, page, panel, char = await _seed_comic(db_session, org_a.org_id)

    refs = await client.post(
        f"{API}/specialty/comic-books/{comic.id}/characters/{char.id}/generate-references", headers=org_a.headers
    )
    assert refs.status_code in (200, 201), refs.text
    assert len(refs.json()["data"]["reference_images"]) == 4

    art_url = f"{API}/specialty/comic-books/{comic.id}/pages/{page.id}/panels/{panel.id}/generate-art"
    assert (await client.post(art_url, json={}, headers=org_b.headers)).status_code == 404
    art = await client.post(art_url, json={}, headers=org_a.headers)
    assert art.status_code == 201, art.text
    data = art.json()["data"]
    assert data["status"] == "generated"  # main answered "queued" and queued nothing
    assert data["art_url"].startswith(f"{API}/specialty/assets/")
    assert "fox on a rooftop" in fake_images[-1]


@pytest.mark.asyncio
async def test_recipe_photo_is_generated_and_saved_on_the_recipe(client, db_session, org_a, fake_s3, fake_images):
    cookbook, recipe = await _seed_recipe(db_session, org_a.org_id, [{"name": "butter", "amount": "1", "unit": "cup"}])

    resp = await client.post(
        f"{API}/specialty/cookbook-books/{cookbook.id}/recipes/{recipe.id}/generate-image",
        json={},
        headers=org_a.headers,
    )

    assert resp.status_code in (200, 201), resp.text
    data = resp.json()["data"]
    assert data["status"] == "generated"
    await db_session.refresh(recipe)
    stored = recipe
    assert stored.image_url == data["image_url"]


# ---------------------------------------------------------------------------
# Uploads and storage round trip
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_childrens_upload_is_stored_and_rejects_non_images(client, db_session, org_a, org_b, fake_s3):
    book, page, _ = await _seed_childrens(db_session, org_a.org_id)
    url = f"{API}/specialty/childrens-books/{book.id}/pages/{page.id}/upload-image"
    png = _line_art_png()

    bad = await client.post(url, files={"file": ("x.png", b"not an image", "image/png")}, headers=org_a.headers)
    _assert_error(bad, 422, "INVALID_IMAGE")
    assert fake_s3.objects == {}

    cross = await client.post(url, files={"file": ("x.png", png, "image/png")}, headers=org_b.headers)
    assert cross.status_code == 404

    ok = await client.post(url, files={"file": ("mine.png", png, "image/png")}, headers=org_a.headers)
    assert ok.status_code in (200, 201), ok.text
    image_url = ok.json()["data"]["image_url"]
    assert (await client.get(image_url, headers=org_a.headers)).content == png


@pytest.mark.asyncio
async def test_storage_round_trip_is_scoped_to_the_org(db_session, org_a, org_b, fake_s3, tenant_bypass):
    stored = await asset_store.store_bytes(
        db_session, org_a.org_id, "coloring/b/p.png", b"\x89PNG data", content_type="image/png"
    )

    assert await asset_store.fetch_bytes(db_session, org_a.org_id, "coloring/b/p.png") == b"\x89PNG data"
    assert await asset_store.fetch_bytes(db_session, org_b.org_id, "coloring/b/p.png") is None

    # Re-storing the same path replaces the object and reuses the asset row.
    again = await asset_store.store_bytes(db_session, org_a.org_id, "coloring/b/p.png", b"v2", content_type="image/png")
    assert again.asset_id == stored.asset_id
    assert await asset_store.fetch_bytes(db_session, org_a.org_id, "coloring/b/p.png") == b"v2"

    from app.core.exceptions import AppException

    with pytest.raises(AppException) as exc:
        await asset_store.read_asset(db_session, org_b.org_id, stored.asset_id)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_storage_not_configured_refuses(db_session, org_a, monkeypatch, tenant_bypass):
    monkeypatch.setattr(asset_store, "_client_override", None)
    monkeypatch.setattr(asset_store, "_storage_configured", lambda: False)

    with pytest.raises(asset_store.StorageNotConfiguredError):
        await asset_store.store_bytes(db_session, org_a.org_id, "x.png", b"data", content_type="image/png")


@pytest.mark.asyncio
async def test_coloring_upload_clean_and_vectorize_use_stored_art(client, db_session, org_a, org_b, fake_s3):
    book, page = await _seed_coloring(db_session, org_a.org_id)
    base = f"{API}/specialty/coloring-books/{book.id}/pages/{page.id}"

    up = await client.post(
        f"{base}/upload", files={"file": ("art.png", _line_art_png(), "image/png")}, headers=org_a.headers
    )
    assert up.status_code in (200, 201), up.text

    # clean-lines reads the stored art back (main read b"" and always 400'd)
    clean = await client.post(f"{base}/clean-lines", headers=org_a.headers)
    assert clean.status_code == 200, clean.text

    assert (await client.post(f"{base}/vectorize", headers=org_b.headers)).status_code == 404
    vec = await client.post(f"{base}/vectorize", headers=org_a.headers)
    assert vec.status_code == 200, vec.text
    svg = await client.get(vec.json()["data"]["vectorized_url"], headers=org_a.headers)
    assert svg.headers["content-type"].startswith("image/svg+xml")
    assert b'<path fill="#000000"' in svg.content and b"M8 8" in svg.content


@pytest.mark.asyncio
async def test_vectorize_without_art_is_400_not_a_blank_svg(client, db_session, org_a, fake_s3):
    book, page = await _seed_coloring(db_session, org_a.org_id)
    resp = await client.post(
        f"{API}/specialty/coloring-books/{book.id}/pages/{page.id}/vectorize", headers=org_a.headers
    )
    _assert_error(resp, 400, "NO_IMAGE_DATA")
    assert fake_s3.objects == {}


# ---------------------------------------------------------------------------
# Photo references
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_photo_upload_stores_file_and_thumbnail(client, db_session, org_a, org_b, fake_s3):
    png = _line_art_png(size=(600, 400))
    resp = await client.post(
        f"{API}/specialty/photo-references",
        files={"file": ("ref.png", png, "image/png")},
        data={"name": "Meadow", "description": "soft light"},
        headers=org_a.headers,
    )

    assert resp.status_code == 201, resp.text
    photo = resp.json()["data"]
    assert (photo["width"], photo["height"]) == (600, 400)
    original = await client.get(photo["file_url"], headers=org_a.headers)
    thumb = await client.get(photo["thumbnail_url"], headers=org_a.headers)
    assert original.content == png
    with Image.open(io.BytesIO(thumb.content)) as img:
        assert max(img.size) == 256
    assert (await client.get(photo["file_url"], headers=org_b.headers)).status_code == 404


@pytest.mark.asyncio
async def test_generate_with_references_generates_and_says_how_refs_were_used(
    client, db_session, org_a, org_b, fake_s3, fake_images
):
    up = await client.post(
        f"{API}/specialty/photo-references",
        files={"file": ("ref.png", _line_art_png(), "image/png")},
        data={"name": "Meadow", "description": "golden hour"},
        headers=org_a.headers,
    )
    ref_id = up.json()["data"]["id"]
    body = {"reference_ids": [ref_id], "prompt": "a picnic"}

    cross = await client.post(f"{API}/specialty/photo-references/generate-with-refs", json=body, headers=org_b.headers)
    _assert_error(cross, 400, "NO_PHOTO_REFERENCES")

    resp = await client.post(f"{API}/specialty/photo-references/generate-with-refs", json=body, headers=org_a.headers)
    assert resp.status_code in (200, 201), resp.text
    data = resp.json()["data"]
    assert data["references_used_as"] == "text_description"
    assert "golden hour" in fake_images[-1]
    assert (await client.get(data["generated_url"], headers=org_a.headers)).status_code == 200


# ---------------------------------------------------------------------------
# Nutrition
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_nutrition_endpoint_saves_a_labelled_estimate(client, db_session, org_a, org_b):
    cookbook, recipe = await _seed_recipe(
        db_session,
        org_a.org_id,
        [{"name": "flour", "amount": "2", "unit": "cups"}, {"name": "dragonfruit foam", "amount": "1", "unit": "cup"}],
    )
    url = f"{API}/specialty/cookbook-books/{cookbook.id}/recipes/{recipe.id}/nutrition"

    assert (await client.post(url, headers=org_b.headers)).status_code == 404
    resp = await client.post(url, headers=org_a.headers)

    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "estimated"
    nutrition = data["nutrition"]
    assert nutrition["estimate"] is True and nutrition["method"]
    assert nutrition["calories"] == round(250 * 3.64 / 4)  # main: 2 ingredients * 80 = 160
    assert nutrition["unmatched_ingredients"] == ["dragonfruit foam"]
    await db_session.refresh(recipe)
    stored = recipe
    assert stored.nutrition["estimate"] is True


# ---------------------------------------------------------------------------
# Batch jobs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_coloring_batch_job_is_persisted_and_org_scoped(client, db_session, org_a, org_b, fake_s3, fake_images):
    book, _ = await _seed_coloring(db_session, org_a.org_id)

    resp = await client.post(
        f"{API}/specialty/coloring-books/{book.id}/batch-generate",
        json={"descriptions": ["a whale", "a starfish"]},
        headers=org_a.headers,
    )
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["data"]["job_id"]
    assert resp.json()["data"]["completed_pages"] == 2

    # A fresh session (a new service instance, nothing in process memory) still finds it.
    from app.core.tenant import tenant_context
    from app.modules.specialty.coloring import service as coloring_service
    from tests.conftest import TestingSessionLocal

    async with TestingSessionLocal() as fresh:
        with tenant_context(org_a.org_id):
            status_a = await coloring_service.get_batch_status(fresh, org_a.org_id, book.id, job_id)
    assert status_a["status"] == "completed" and status_a["completed_pages"] == 2
    page_ids = {r["page_id"] for r in status_a["results"]}
    assert len(page_ids) == 2

    url = f"{API}/specialty/coloring-books/{book.id}/batch-generate/{job_id}/status"
    assert (await client.get(url, headers=org_a.headers)).status_code == 200
    assert (await client.get(url, headers=org_b.headers)).status_code == 404
    bogus = f"{API}/specialty/coloring-books/{book.id}/batch-generate/not-a-uuid/status"
    assert (await client.get(bogus, headers=org_a.headers)).status_code == 404

    # The generated pages are real rows with stored art.
    with tenant_context(org_a.org_id):
        pages = (
            (await db_session.execute(select(ColoringBookPage).where(ColoringBookPage.book_id == book.id)))
            .scalars()
            .all()
        )
    generated = [p for p in pages if str(p.id) in page_ids]
    assert all(p.cleaned_url and p.cleaned_url.startswith(f"{API}/specialty/assets/") for p in generated)


@pytest.mark.asyncio
async def test_coloring_batch_without_provider_fails_honestly(client, db_session, org_a, fake_s3, no_image_provider):
    book, _ = await _seed_coloring(db_session, org_a.org_id)
    resp = await client.post(
        f"{API}/specialty/coloring-books/{book.id}/batch-generate",
        json={"descriptions": ["a", "b", "c"]},
        headers=org_a.headers,
    )
    assert resp.status_code == 202, resp.text
    data = resp.json()["data"]
    assert data["status"] == "failed" and data["completed_pages"] == 0
    assert fake_s3.objects == {}


@pytest.mark.asyncio
async def test_batch_factory_status_is_404_for_another_org(client, db_session, org_a, org_b):
    created = await client.post(
        f"{API}/specialty/batch", json={"book_type": "coloring", "config": {"volumes_total": 2}}, headers=org_a.headers
    )
    assert created.status_code == 201, created.text
    job_id = created.json()["data"]["job_id"]

    own = await client.get(f"{API}/specialty/batch/{job_id}/status", headers=org_a.headers)
    other = await client.get(f"{API}/specialty/batch/{job_id}/status", headers=org_b.headers)
    assert own.status_code == 200
    assert other.status_code == 404  # main: 200 with an error body


# ---------------------------------------------------------------------------
# Series / provenance explicit org filters (defence in depth under a bypass)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_series_and_provenance_filter_by_org_even_inside_a_bypass(db_session, org_a, org_b, tenant_bypass):
    from app.core.exceptions import NotFoundError
    from app.modules.specialty.shared import provenance, series_manager

    series = await series_manager.create_series(db_session, org_id=org_a.org_id, name="Calm Seas", book_type="coloring")
    book_id = uuid.uuid4()
    await provenance.create_provenance_record(
        db_session, org_a.org_id, "coloring", book_id, None, "line_art", "dall-e-3", "waves", None
    )
    await db_session.commit()

    assert (await series_manager.get_series(db_session, series.id, org_id=org_a.org_id)).name == "Calm Seas"
    with pytest.raises(NotFoundError):
        await series_manager.get_series(db_session, series.id, org_id=org_b.org_id)
    with pytest.raises(NotFoundError):
        await series_manager.lock_branding(db_session, series.id, org_id=org_b.org_id)
    locked = await series_manager.lock_branding(db_session, series.id, org_id=org_a.org_id)
    assert locked.branding_locked is True

    assert len(await provenance.get_provenance(db_session, "coloring", book_id, org_id=org_a.org_id)) == 1
    assert await provenance.get_provenance(db_session, "coloring", book_id, org_id=org_b.org_id) == []


# ---------------------------------------------------------------------------
# Celery tasks: org_id + tenant_context
# ---------------------------------------------------------------------------


class _TaskStub:
    def retry(self, exc=None):
        return RuntimeError(f"retry: {exc!r}")


@pytest.mark.asyncio
async def test_batch_factory_task_cannot_touch_another_orgs_job(db_session, org_a, org_b, monkeypatch):
    from app.core.tenant import tenant_context
    from app.modules.specialty.models.enums import BatchStatus
    from app.modules.specialty.models.shared import BatchJob
    from app.tasks import specialty_tasks
    from tests.conftest import TestingSessionLocal

    monkeypatch.setattr(specialty_tasks, "async_session", TestingSessionLocal)
    monkeypatch.setattr(specialty_tasks, "_publish_event", lambda *a, **k: None)
    job = BatchJob(
        org_id=org_a.org_id, book_type="coloring", status=BatchStatus.pending, volumes_total=1, pages_total=1
    )
    db_session.add(job)
    await db_session.commit()

    with tenant_context(org_b.org_id), pytest.raises(RuntimeError, match="retry"):
        await specialty_tasks._process_batch_factory_async(_TaskStub(), str(job.id), str(org_b.org_id))

    job_id = job.id
    with tenant_context(org_a.org_id):
        await specialty_tasks._process_batch_factory_async(_TaskStub(), str(job_id), str(org_a.org_id))
        async with TestingSessionLocal() as fresh:
            refreshed = (await fresh.execute(select(BatchJob).where(BatchJob.id == job_id))).scalar_one()
    assert refreshed.status != BatchStatus.pending


@pytest.mark.asyncio
async def test_coloring_batch_task_runs_in_the_books_org_only(
    db_session, org_a, org_b, fake_s3, fake_images, monkeypatch
):
    from app.tasks import specialty_tasks
    from tests.conftest import TestingSessionLocal

    monkeypatch.setattr(specialty_tasks, "async_session", TestingSessionLocal)
    monkeypatch.setattr(specialty_tasks, "_publish_event", lambda *a, **k: None)
    book, _ = await _seed_coloring(db_session, org_a.org_id)

    with pytest.raises(RuntimeError, match="retry"):
        await specialty_tasks._generate_coloring_pages_async(
            _TaskStub(), str(book.id), ["x"], True, "job-1", str(org_b.org_id)
        )
    assert fake_s3.objects == {}

    result = await specialty_tasks._generate_coloring_pages_async(
        _TaskStub(), str(book.id), ["a whale"], True, "job-2", str(org_a.org_id)
    )
    assert result["completed_pages"] == 1
    assert all(k.startswith(f"orgs/{org_a.org_id}/") for k in fake_s3.objects)


@pytest.mark.asyncio
async def test_book_in_org_check(db_session, org_a, org_b, tenant_bypass):
    from app.tasks.specialty_tasks import _book_in_org

    book, _ = await _seed_coloring(db_session, org_a.org_id)
    assert await _book_in_org(db_session, "coloring", str(book.id), str(org_a.org_id)) is True
    assert await _book_in_org(db_session, "coloring", str(book.id), str(org_b.org_id)) is False
    assert await _book_in_org(db_session, "nonsense", str(book.id), str(org_a.org_id)) is False


def test_tasks_require_org_id():
    import inspect

    from app.tasks import specialty_tasks

    for name in (
        "generate_coloring_pages_batch",
        "run_batch_quality_check",
        "generate_puzzle_batch",
        "process_batch_factory_job",
        "generate_accessibility_variant",
        "export_book_task",
    ):
        params = inspect.signature(getattr(specialty_tasks, name).run).parameters
        assert "org_id" in params, name
        assert params["org_id"].default is inspect.Parameter.empty, name


# ---------------------------------------------------------------------------
# book_series accepts trade series (for P-10's read-through analytics)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("book_type", ["fiction", "nonfiction", "comic"])
async def test_series_can_be_a_trade_series(client, org_a, org_b, book_type):
    resp = await client.post(
        f"{API}/specialty/series", json={"name": "The Long Road", "book_type": book_type}, headers=org_a.headers
    )
    assert resp.status_code == 201, resp.text
    series = resp.json()["data"]
    assert series["book_type"] == book_type

    assert (await client.get(f"{API}/specialty/series/{series['id']}", headers=org_a.headers)).status_code == 200
    assert (await client.get(f"{API}/specialty/series/{series['id']}", headers=org_b.headers)).status_code == 404


@pytest.mark.asyncio
async def test_series_rejects_an_unknown_book_type(client, org_a):
    resp = await client.post(
        f"{API}/specialty/series", json={"name": "Odd", "book_type": "screenplay"}, headers=org_a.headers
    )
    _assert_error(resp, 422, "INVALID_BOOK_TYPE")


@pytest.mark.asyncio
async def test_chapter_list_carries_its_recipes(client, db_session, org_a, org_b):
    """The cookbook editor lists recipes from the chapters response (main: chapters had no recipes)."""
    cookbook, recipe = await _seed_recipe(db_session, org_a.org_id, [])
    url = f"{API}/specialty/cookbook-books/{cookbook.id}/chapters"

    resp = await client.get(url, headers=org_a.headers)

    assert resp.status_code == 200, resp.text
    chapters = resp.json()["data"]
    assert [r["id"] for r in chapters[0]["recipes"]] == [str(recipe.id)]
    assert (await client.get(url, headers=org_b.headers)).status_code == 404
