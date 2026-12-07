"""Q-05: the four specialty calls the frontend made into nothing now have routes.

On main, each of these answered 404 (no backend operation; the contract check
carried them in KNOWN_DEAD):

* GET  /specialty/childrens-books/{id}/validate-translation   (BilingualEditor)
* POST /specialty/childrens-books/{id}/sync-translations      (BilingualEditor)
* POST /specialty/childrens-books/{id}/fix-rhymes             (TextAnalysisPanel)
* POST /specialty/shared/review-feedback/analyze              (useAnalyzeFeedback)

Each route uses an existing service, AI work goes through the LLM factory (a
fake provider here, 503 with none), and every one is checked from a second org.
No network.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.modules.llm_orchestration import factory
from app.modules.llm_orchestration.providers.base import (
    BaseLLMProvider,
    LLMRequest,
    LLMResponse,
    LLMStreamChunk,
)
from app.modules.llm_orchestration.router_config import ProviderName
from app.modules.specialty.childrens.service import TRANSLATION_SOURCE_KEY
from app.modules.specialty.models.childrens import ChildrensBook, ChildrensBookPage
from app.modules.specialty.models.coloring import ColoringBook
from app.modules.specialty.models.puzzles import PuzzleBook

API = "/api/v1"
BOOKS = f"{API}/specialty/childrens-books"
FEEDBACK = f"{API}/specialty/shared/review-feedback/analyze"

# Six lines; lines 5 and 6 are far off the average length, so the rhyme check
# reports a meter issue and the page is sent for a fix.
UNEVEN_VERSE = (
    "Up in the sky so blue\n"
    "The birds sang something new\n"
    "They flew around the tree\n"
    "And landed by the sea\n"
    "The moon came out at night and shone very very bright on everyone\n"
    "The end"
)
# Two lines that rhyme and nothing else: no issue, so no LLM call.
CLEAN_COUPLET = "I see a cat\nIt wears a hat"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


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


@pytest.fixture
def no_llm_provider(monkeypatch):
    monkeypatch.setattr(
        factory,
        "get_settings",
        lambda: SimpleNamespace(
            ANTHROPIC_API_KEY="YOUR_ANTHROPIC_API_KEY_HERE",
            OPENAI_API_KEY="YOUR_OPENAI_API_KEY_HERE",
        ),
    )


@pytest.fixture
def fake_llm(monkeypatch):
    def install(content: str) -> FakeAnthropic:
        provider = FakeAnthropic(content)
        monkeypatch.setattr(
            factory,
            "get_settings",
            lambda: SimpleNamespace(ANTHROPIC_API_KEY="sk-ant-fake-key", OPENAI_API_KEY=""),
        )
        monkeypatch.setitem(factory.DEFAULT_PROVIDER_FACTORIES, ProviderName.ANTHROPIC, lambda _key: provider)
        return provider

    return install


# ---------------------------------------------------------------------------
# Seeds and reads
# ---------------------------------------------------------------------------


async def _seed_book(db, org_id, pages: list[dict], **book_fields) -> ChildrensBook:
    fields = {
        "title": "Bramble's Day",
        "author": "A. Author",
        "age_range": "preschool",
        "page_count": 24,
        "trim_size": "8.5x8.5",
        "illustration_style": "watercolor",
        "color_palette": "bright",
        "story_mode": "ai_generated",
        "fear_intensity": "none",
        "status": "draft",
    }
    fields.update(book_fields)
    book = ChildrensBook(id=uuid.uuid4(), org_id=org_id, **fields)
    db.add(book)
    for number, page in enumerate(pages, start=1):
        db.add(ChildrensBookPage(id=uuid.uuid4(), book_id=book.id, page_number=number, **page))
    await db.commit()
    return book


async def _pages(db, tenant_ctx, org_id, book_id) -> list[SimpleNamespace]:
    """The book's pages as stored now, copied out as plain values."""
    with tenant_ctx(org_id):
        result = await db.execute(
            select(
                ChildrensBookPage.id,
                ChildrensBookPage.text_content,
                ChildrensBookPage.translated_text,
                ChildrensBookPage.metadata_json,
            )
            .where(ChildrensBookPage.book_id == book_id)
            .order_by(ChildrensBookPage.page_number)
        )
        return [SimpleNamespace(**row._mapping) for row in result.all()]


def _prompts(provider: FakeAnthropic) -> set[str]:
    """Distinct prompts sent. The orchestrator may resend one prompt to a
    fallback model when it rates a (fake, very short) answer low, so the
    number of provider calls is not the number of pages translated."""
    return {r.prompt for r in provider.requests}


def _data(resp) -> dict:
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _assert_not_found(resp) -> None:
    """The app's own NOT_FOUND, not the router's 404 for a path it does not have."""
    assert resp.status_code == 404, resp.text
    assert resp.json()["error"]["code"] == "NOT_FOUND"


def _assert_503(resp) -> None:
    assert resp.status_code == 503, resp.text
    assert resp.json()["error"]["code"] == "LLM_PROVIDER_NOT_CONFIGURED"


# ---------------------------------------------------------------------------
# validate-translation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_validate_translation_reports_the_stored_pages(client, db_session, org_a):
    book = await _seed_book(
        db_session,
        org_a.org_id,
        [
            {"text_content": "The fox ran home.", "translated_text": "El zorro corrió a casa."},
            {"text_content": "The moon was bright.", "translated_text": None},
        ],
        is_bilingual=True,
        bilingual_language="Spanish",
    )

    data = _data(await client.get(f"{BOOKS}/{book.id}/validate-translation", headers=org_a.headers))

    assert data["book_id"] == str(book.id)
    assert data["target_language"] == "Spanish"
    assert data["page_count_match"] is True
    assert data["valid"] is False
    assert [(i["type"], i.get("page")) for i in data["issues"]] == [("missing_translation", 2)]
    assert 0 <= data["original_readability"] <= 100
    assert 0 <= data["translated_readability"] <= 100


@pytest.mark.asyncio
async def test_validate_translation_resolves_every_stored_age_range(client, db_session, org_a):
    """A saved book stores AgeRange values; the validator used to know only its own keys."""
    for age in ("baby", "toddler", "preschool", "early_reader", "chapter_book", "middle_grade"):
        book = await _seed_book(
            db_session, org_a.org_id, [{"text_content": "Hi.", "translated_text": "Hola."}], age_range=age
        )
        data = _data(await client.get(f"{BOOKS}/{book.id}/validate-translation", headers=org_a.headers))
        assert data["valid"] is True, (age, data)


@pytest.mark.asyncio
async def test_validate_translation_of_another_orgs_book_is_404(client, db_session, org_a, org_b):
    book = await _seed_book(db_session, org_a.org_id, [{"text_content": "Secret text."}])

    resp = await client.get(f"{BOOKS}/{book.id}/validate-translation", headers=org_b.headers)

    _assert_not_found(resp)
    assert "Secret" not in resp.text
    # Control: the route exists and the owner gets an answer for the same book.
    _data(await client.get(f"{BOOKS}/{book.id}/validate-translation", headers=org_a.headers))


# ---------------------------------------------------------------------------
# sync-translations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sync_retranslates_only_the_pages_whose_source_changed(client, db_session, org_a, fake_llm, tenant_ctx):
    book = await _seed_book(
        db_session,
        org_a.org_id,
        [{"text_content": "The fox ran home."}, {"text_content": "The moon was bright."}],
    )
    first = fake_llm("PRIMERA")
    _data(await client.post(f"{BOOKS}/{book.id}/translate", json={"target_language": "Spanish"}, headers=org_a.headers))
    assert len(_prompts(first)) == 2

    pages = await _pages(db_session, tenant_ctx, org_a.org_id, book.id)
    assert [p.metadata_json[TRANSLATION_SOURCE_KEY] for p in pages] == ["The fox ran home.", "The moon was bright."]

    # The author edits page 1 only.
    _data(
        await client.patch(
            f"{BOOKS}/{book.id}/pages/{pages[0].id}",
            json={"text_content": "The fox ran all the way home."},
            headers=org_a.headers,
        )
    )

    second = fake_llm("SEGUNDA")
    data = _data(await client.post(f"{BOOKS}/{book.id}/sync-translations", headers=org_a.headers))

    assert data["changed_pages"] == [1]
    assert data["unchanged_pages"] == [2]
    assert data["total_changed"] == 1
    [prompt] = _prompts(second)
    assert "The fox ran all the way home." in prompt
    assert [p["translated_text"] for p in data["pages"]] == ["SEGUNDA", "PRIMERA"]

    pages = await _pages(db_session, tenant_ctx, org_a.org_id, book.id)
    assert [p.translated_text for p in pages] == ["SEGUNDA", "PRIMERA"]
    assert pages[0].metadata_json[TRANSLATION_SOURCE_KEY] == "The fox ran all the way home."

    # Nothing changed since: a second sync translates nothing.
    third = fake_llm("TERCERA")
    data = _data(await client.post(f"{BOOKS}/{book.id}/sync-translations", headers=org_a.headers))
    assert data["total_changed"] == 0
    assert third.requests == []


@pytest.mark.asyncio
async def test_sync_treats_a_page_with_no_recorded_source_as_changed(client, db_session, org_a, fake_llm):
    """Translated before sources were recorded: re-translate, never call it up to date."""
    book = await _seed_book(
        db_session,
        org_a.org_id,
        [{"text_content": "The fox ran home.", "translated_text": "viejo"}],
        is_bilingual=True,
        bilingual_language="Spanish",
    )
    provider = fake_llm("nuevo")

    data = _data(await client.post(f"{BOOKS}/{book.id}/sync-translations", headers=org_a.headers))

    assert data["changed_pages"] == [1]
    assert data["pages"][0]["translated_text"] == "nuevo"
    assert len(_prompts(provider)) == 1


@pytest.mark.asyncio
async def test_sync_without_a_translation_is_422(client, db_session, org_a, fake_llm):
    book = await _seed_book(db_session, org_a.org_id, [{"text_content": "The fox ran home."}])
    provider = fake_llm("x")

    resp = await client.post(f"{BOOKS}/{book.id}/sync-translations", headers=org_a.headers)

    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    assert provider.requests == []


@pytest.mark.asyncio
async def test_sync_without_a_provider_is_503_and_saves_nothing(client, db_session, org_a, no_llm_provider, tenant_ctx):
    book = await _seed_book(
        db_session,
        org_a.org_id,
        [{"text_content": "The fox ran home.", "translated_text": "viejo"}],
        is_bilingual=True,
        bilingual_language="Spanish",
    )

    _assert_503(await client.post(f"{BOOKS}/{book.id}/sync-translations", headers=org_a.headers))

    pages = await _pages(db_session, tenant_ctx, org_a.org_id, book.id)
    assert pages[0].translated_text == "viejo"


@pytest.mark.asyncio
async def test_sync_of_another_orgs_book_is_404_and_calls_no_llm(client, db_session, org_a, org_b, fake_llm):
    book = await _seed_book(
        db_session,
        org_a.org_id,
        [{"text_content": "The fox ran home.", "translated_text": "viejo"}],
        is_bilingual=True,
        bilingual_language="Spanish",
    )
    provider = fake_llm("robado")

    resp = await client.post(f"{BOOKS}/{book.id}/sync-translations", headers=org_b.headers)

    _assert_not_found(resp)
    assert provider.requests == []
    # Control: the owner's sync of the same book does run.
    assert _data(await client.post(f"{BOOKS}/{book.id}/sync-translations", headers=org_a.headers))["total_changed"] == 1


# ---------------------------------------------------------------------------
# fix-rhymes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fix_rhymes_returns_suggestions_for_pages_with_issues_and_saves_nothing(
    client, db_session, org_a, fake_llm, tenant_ctx
):
    book = await _seed_book(
        db_session,
        org_a.org_id,
        [{"text_content": UNEVEN_VERSE}, {"text_content": CLEAN_COUPLET}, {"text_content": "One line."}],
    )
    provider = fake_llm("Up in the sky so blue\nThe birds sang something new")

    data = _data(await client.post(f"{BOOKS}/{book.id}/fix-rhymes", headers=org_a.headers))

    assert data["pages_checked"] == 3
    assert data["pages_with_issues"] == 1
    assert data["applied"] is False
    [suggestion] = data["suggestions"]
    assert suggestion["page_number"] == 1
    assert suggestion["original"] == UNEVEN_VERSE
    assert suggestion["fixed_text"] == "Up in the sky so blue\nThe birds sang something new"
    assert any("Meter" in issue for issue in suggestion["issues"])
    assert data["fixed_text"] == suggestion["fixed_text"]

    [prompt] = _prompts(provider)
    assert UNEVEN_VERSE in prompt
    assert all("rhyme editor" in (r.system_prompt or "") for r in provider.requests)

    pages = await _pages(db_session, tenant_ctx, org_a.org_id, book.id)
    assert pages[0].text_content == UNEVEN_VERSE


@pytest.mark.asyncio
async def test_fix_rhymes_with_nothing_to_fix_calls_no_llm(client, db_session, org_a, no_llm_provider):
    book = await _seed_book(db_session, org_a.org_id, [{"text_content": CLEAN_COUPLET}])

    data = _data(await client.post(f"{BOOKS}/{book.id}/fix-rhymes", headers=org_a.headers))

    assert data["suggestions"] == []
    assert data["pages_with_issues"] == 0


@pytest.mark.asyncio
async def test_fix_rhymes_without_a_provider_is_503(client, db_session, org_a, no_llm_provider):
    book = await _seed_book(db_session, org_a.org_id, [{"text_content": UNEVEN_VERSE}])

    _assert_503(await client.post(f"{BOOKS}/{book.id}/fix-rhymes", headers=org_a.headers))


@pytest.mark.asyncio
async def test_fix_rhymes_on_another_orgs_book_is_404_and_calls_no_llm(client, db_session, org_a, org_b, fake_llm):
    book = await _seed_book(db_session, org_a.org_id, [{"text_content": UNEVEN_VERSE}])
    provider = fake_llm("x")

    resp = await client.post(f"{BOOKS}/{book.id}/fix-rhymes", headers=org_b.headers)

    _assert_not_found(resp)
    assert provider.requests == []
    # Control: the owner gets suggestions for the same book.
    assert _data(await client.post(f"{BOOKS}/{book.id}/fix-rhymes", headers=org_a.headers))["pages_with_issues"] == 1


# ---------------------------------------------------------------------------
# review-feedback/analyze
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_review_feedback_maps_complaints_for_the_orgs_book(client, db_session, org_a):
    book = await _seed_book(db_session, org_a.org_id, [])

    data = _data(
        await client.post(
            FEEDBACK,
            json={
                "complaints": ["pages thin", "Washed out", "the cover smelled odd"],
                "book_type": "childrens-books",
                "book_id": str(book.id),
            },
            headers=org_a.headers,
        )
    )

    assert data["book_type"] == "childrens-books"
    assert data["book_id"] == str(book.id)
    assert [(a["complaint"], a["category"], a["action"]) for a in data["actions"]] == [
        ("pages thin", "print_quality", "change_paper_type"),
        ("Washed out", "color_quality", "run_cmyk_softproof"),
        ("the cover smelled odd", "unknown", "manual_review"),
    ]
    assert all(a["suggested_fix"] for a in data["actions"])


@pytest.mark.asyncio
async def test_review_feedback_works_for_coloring_and_puzzle_books(client, db_session, org_a):
    coloring = ColoringBook(id=uuid.uuid4(), org_id=org_a.org_id, title="Ocean Calm")
    puzzle = PuzzleBook(id=uuid.uuid4(), org_id=org_a.org_id, title="Word Hunt")
    db_session.add_all([coloring, puzzle])
    await db_session.commit()

    for book_type, book_id, complaint, action in (
        ("coloring-books", coloring.id, "colors too dark", "adjust_ink_coverage"),
        ("puzzle-books", puzzle.id, "wrong answers", "verify_answer_keys"),
    ):
        data = _data(
            await client.post(
                FEEDBACK,
                json={"complaints": [complaint], "book_type": book_type, "book_id": str(book_id)},
                headers=org_a.headers,
            )
        )
        assert [a["action"] for a in data["actions"]] == [action]


@pytest.mark.asyncio
async def test_review_feedback_for_another_orgs_book_is_404(client, db_session, org_a, org_b):
    book = await _seed_book(db_session, org_a.org_id, [])

    body = {"complaints": ["pages thin"], "book_type": "childrens-books", "book_id": str(book.id)}

    _assert_not_found(await client.post(FEEDBACK, json=body, headers=org_b.headers))
    # Control: the owner gets the analysis for the same body.
    assert len(_data(await client.post(FEEDBACK, json=body, headers=org_a.headers))["actions"]) == 1


@pytest.mark.asyncio
async def test_review_feedback_checks_the_book_under_its_own_type(client, db_session, org_a):
    """A children's book id sent as a coloring book is not found, not analysed."""
    book = await _seed_book(db_session, org_a.org_id, [])

    body = {"complaints": ["pages thin"], "book_type": "coloring-books", "book_id": str(book.id)}

    _assert_not_found(await client.post(FEEDBACK, json=body, headers=org_a.headers))
    # Control: under its real type the same id is found.
    _data(await client.post(FEEDBACK, json={**body, "book_type": "childrens-books"}, headers=org_a.headers))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"complaints": [], "book_type": "childrens-books"},
        {"complaints": ["   "], "book_type": "childrens-books"},
        {"complaints": ["x" * 501], "book_type": "childrens-books"},
        {"complaints": ["pages thin"] * 51, "book_type": "childrens-books"},
        {"complaints": ["pages thin"], "book_type": "cookbooks"},
    ],
)
async def test_review_feedback_rejects_bad_input(client, db_session, org_a, body):
    book = await _seed_book(db_session, org_a.org_id, [])

    resp = await client.post(FEEDBACK, json={**body, "book_id": str(book.id)}, headers=org_a.headers)

    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_review_feedback_requires_a_login(client):
    resp = await client.post(
        FEEDBACK,
        json={"complaints": ["pages thin"], "book_type": "childrens-books", "book_id": str(uuid.uuid4())},
    )

    assert resp.status_code == 401, resp.text
