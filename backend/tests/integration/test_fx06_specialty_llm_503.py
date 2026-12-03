"""FX-06: specialty AI endpoints answer 503 without a provider, real content with one.

On main these endpoints returned 200/201 with empty content (an empty word
list, a comic whose script_text was saved as ""), because no LLM provider was
ever registered. Fake providers only; no network.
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
from app.modules.specialty.models.childrens import ChildrensBook, ChildrensBookCharacter
from app.modules.specialty.models.comic import Comic

# Tenant guard (D-6): these tests call services and query the DB directly, with
# no request to set an org context; they pass explicit org ids and test the
# services' own filters, so the test body runs inside an explicit bypass.
pytestmark = pytest.mark.usefixtures("tenant_bypass")

API = "/api/v1"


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
    """Settings with only placeholder keys: nothing can be registered."""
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
    """Configure a fake Anthropic key and route it to a FakeAnthropic provider."""
    holder: dict[str, FakeAnthropic] = {}

    def install(content: str) -> FakeAnthropic:
        provider = FakeAnthropic(content)
        holder["provider"] = provider
        monkeypatch.setattr(
            factory,
            "get_settings",
            lambda: SimpleNamespace(ANTHROPIC_API_KEY="sk-ant-fake-key", OPENAI_API_KEY=""),
        )
        monkeypatch.setitem(factory.DEFAULT_PROVIDER_FACTORIES, ProviderName.ANTHROPIC, lambda _key: provider)
        return provider

    return install


def _assert_503(resp, code: str) -> dict:
    assert resp.status_code == 503, resp.text
    error = resp.json()["error"]
    assert error["code"] == code
    assert error["message"]
    return error


# ---------------------------------------------------------------------------
# Puzzle word list (no DB)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_word_list_without_provider_is_503_not_an_empty_list(client, org_a, no_llm_provider):
    resp = await client.post(
        f"{API}/specialty/puzzle-books/generate-word-list",
        json={"theme": "fruit", "count": 3, "difficulty": "standard"},
        headers=org_a.headers,
    )

    error = _assert_503(resp, "LLM_PROVIDER_NOT_CONFIGURED")
    assert "ANTHROPIC_API_KEY" in error["message"]


@pytest.mark.asyncio
async def test_word_list_with_provider_returns_its_words(client, org_a, fake_llm):
    provider = fake_llm('["APPLE", "BANANA", "CHERRY"]')

    resp = await client.post(
        f"{API}/specialty/puzzle-books/generate-word-list",
        json={"theme": "fruit", "count": 3, "difficulty": "standard"},
        headers=org_a.headers,
    )

    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["words"] == ["APPLE", "BANANA", "CHERRY"]
    assert "fruit" in provider.requests[0].prompt


# ---------------------------------------------------------------------------
# Comic script (persists the generated text)
# ---------------------------------------------------------------------------


async def _seed_comic(db_session, org_id) -> uuid.UUID:
    comic_id = uuid.uuid4()
    db_session.add(Comic(id=comic_id, org_id=org_id, title="Night Fox", premise="A fox guards the city."))
    await db_session.commit()
    return comic_id


@pytest.mark.asyncio
async def test_comic_script_without_provider_is_503_and_saves_nothing(client, db_session, org_a, no_llm_provider):
    comic_id = await _seed_comic(db_session, org_a.org_id)

    resp = await client.post(f"{API}/specialty/comic-books/{comic_id}/generate-script", json={}, headers=org_a.headers)

    _assert_503(resp, "LLM_PROVIDER_NOT_CONFIGURED")
    db_session.expire_all()
    stored = (await db_session.execute(select(Comic).where(Comic.id == comic_id))).scalar_one()
    assert stored.script_text is None


@pytest.mark.asyncio
async def test_comic_script_with_provider_saves_the_generated_script(client, db_session, org_a, fake_llm):
    script = "PAGE 1:\nPANEL 1: The fox on a rooftop.\nDIALOGUE: FOX: Quiet night."
    fake_llm(script)
    comic_id = await _seed_comic(db_session, org_a.org_id)

    resp = await client.post(f"{API}/specialty/comic-books/{comic_id}/generate-script", json={}, headers=org_a.headers)

    assert resp.status_code == 201, resp.text
    assert resp.json()["data"]["script_text"] == script
    db_session.expire_all()
    stored = (await db_session.execute(select(Comic).where(Comic.id == comic_id))).scalar_one()
    assert stored.script_text == script


# ---------------------------------------------------------------------------
# Children's character references (image generation)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_character_references_refuse_instead_of_storing_empty_urls(client, db_session, org_a, fake_llm):
    fake_llm("this text would have been parsed as an image URL")
    book_id, character_id = uuid.uuid4(), uuid.uuid4()
    book = ChildrensBook(
        id=book_id,
        org_id=org_a.org_id,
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
    character = ChildrensBookCharacter(id=character_id, book_id=book_id, name="Bramble")
    db_session.add_all([book, character])
    await db_session.commit()

    resp = await client.post(
        f"{API}/specialty/childrens-books/{book_id}/characters/{character_id}/generate-references",
        headers=org_a.headers,
    )

    _assert_503(resp, "IMAGE_GENERATION_NOT_CONFIGURED")
    db_session.expire_all()
    stored = (
        await db_session.execute(select(ChildrensBookCharacter).where(ChildrensBookCharacter.id == character_id))
    ).scalar_one()
    assert not stored.reference_images
