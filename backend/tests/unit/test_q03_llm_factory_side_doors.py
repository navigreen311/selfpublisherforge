"""Q-03: the last five LLM SDK side doors go through llm_orchestration.factory.

review_intelligence (sentiment + acquisition tips), knowledge_vault (fact
extraction, summaries, research suggestions) and cover_design (DALL-E cover
images) each built their own ``anthropic.AsyncAnthropic`` / ``openai.AsyncOpenAI``
client. Those calls had no routing, no budget check and recorded no cost.
Every one now gets its provider from the shared factory: a fake provider
registered there serves them, no key means 503 (or the module's existing
honest fallback), and the org's usage is recorded.

Images: ``BaseLLMProvider.generate_image`` (OpenAI implements it, text-only
providers raise ImageGenerationUnsupportedError) behind
``factory.generate_image``.

No SDK client and no network: the fakes replace the factory's provider
constructors and Redis is switched off for the cache and the cost tracker.
"""

from __future__ import annotations

import ast
import base64
import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.config import get_settings
from app.modules.llm_orchestration import factory
from app.modules.llm_orchestration.cache import SemanticCache
from app.modules.llm_orchestration.cost_tracker import CostTracker
from app.modules.llm_orchestration.providers.base import (
    BaseLLMProvider,
    ImageGenerationError,
    ImageGenerationUnsupportedError,
    ImageRequest,
    ImageResponse,
    LLMRequest,
    LLMResponse,
    LLMStreamChunk,
)
from app.modules.llm_orchestration.router_config import ProviderName

BACKEND = Path(__file__).resolve().parents[2]
APP = BACKEND / "app"
PROVIDERS_DIR = APP / "modules" / "llm_orchestration" / "providers"

INPUT_TOKENS = 200
OUTPUT_TOKENS = 80
FAKE_IMAGE_URL = "https://images.example.test/q03-cover.png"


class FakeTextProvider(BaseLLMProvider):
    """Stands in for AnthropicProvider; records every request it serves."""

    def __init__(self, content: str = "") -> None:
        self.content = content
        self.requests: list[LLMRequest] = []

    @property
    def provider_name(self) -> str:
        return "anthropic"

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(
            model_id=request.model_id,
            content=self.content,
            input_tokens=INPUT_TOKENS,
            output_tokens=OUTPUT_TOKENS,
            total_tokens=INPUT_TOKENS + OUTPUT_TOKENS,
            finish_reason="end_turn" if self.content else "error",
        )

    async def generate_stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamChunk]:  # type: ignore[override]
        raise AssertionError("not used")
        yield  # pragma: no cover

    async def health_check(self) -> bool:
        return True


class FakeImageProvider(FakeTextProvider):
    """Stands in for OpenAIProvider: implements generate_image."""

    def __init__(self) -> None:
        super().__init__()
        self.image_requests: list[ImageRequest] = []

    @property
    def provider_name(self) -> str:
        return "openai"

    async def generate_image(self, request: ImageRequest) -> ImageResponse:
        self.image_requests.append(request)
        return ImageResponse(
            model_id=request.model_id or "dall-e-3",
            url=FAKE_IMAGE_URL,
            size=request.size,
            quality=request.quality,
            revised_prompt=f"revised: {request.prompt}",
        )


async def _no_redis(self: Any) -> None:
    return None


@pytest.fixture
def no_redis(monkeypatch):
    monkeypatch.setattr(SemanticCache, "_get_redis", _no_redis)
    monkeypatch.setattr(CostTracker, "_get_redis", _no_redis)


@pytest.fixture
def usage(monkeypatch, no_redis) -> dict[str, list[dict[str, Any]]]:
    """Every CostTracker.record_usage / record_spend call."""
    calls: dict[str, list[dict[str, Any]]] = {"usage": [], "spend": []}
    original_usage = CostTracker.record_usage
    original_spend = CostTracker.record_spend

    async def spy_usage(self, org_id, model_id, task_type, input_tokens, output_tokens):
        record = await original_usage(
            self,
            org_id=org_id,
            model_id=model_id,
            task_type=task_type,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        calls["usage"].append(
            {
                "org_id": org_id,
                "model_id": model_id,
                "task_type": task_type,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cost_usd": record.cost_usd,
            }
        )
        return record

    async def spy_spend(self, org_id, cost_usd):
        calls["spend"].append({"org_id": org_id, "cost_usd": cost_usd})
        return await original_spend(self, org_id, cost_usd)

    monkeypatch.setattr(CostTracker, "record_usage", spy_usage)
    monkeypatch.setattr(CostTracker, "record_spend", spy_spend)
    return calls


def _set_keys(monkeypatch, anthropic: str, openai: str) -> None:
    s = get_settings()
    monkeypatch.setattr(s, "ANTHROPIC_API_KEY", anthropic)
    monkeypatch.setattr(s, "OPENAI_API_KEY", openai)


@pytest.fixture
def text_provider(monkeypatch, no_redis) -> FakeTextProvider:
    """A configured Anthropic key whose provider is the fake, via the real factory."""
    provider = FakeTextProvider()
    _set_keys(monkeypatch, "sk-ant-q03-test", "")
    monkeypatch.setitem(factory.DEFAULT_PROVIDER_FACTORIES, ProviderName.ANTHROPIC, lambda key: provider)
    return provider


@pytest.fixture
def image_provider(monkeypatch, no_redis) -> FakeImageProvider:
    """A configured OpenAI key whose provider is the fake image provider."""
    provider = FakeImageProvider()
    _set_keys(monkeypatch, "", "sk-q03-test")
    monkeypatch.setitem(factory.DEFAULT_PROVIDER_FACTORIES, ProviderName.OPENAI, lambda key: provider)
    return provider


@pytest.fixture
def no_key(monkeypatch, no_redis) -> list[str]:
    """No key configured; records any attempt to build a provider anyway."""
    built: list[str] = []
    _set_keys(monkeypatch, "", "YOUR_OPENAI_API_KEY_HERE")
    for name in (ProviderName.ANTHROPIC, ProviderName.OPENAI):
        monkeypatch.setitem(
            factory.DEFAULT_PROVIDER_FACTORIES,
            name,
            lambda key, _n=name: built.append(_n.value) or FakeTextProvider(),
        )
    return built


# ---------------------------------------------------------------------------
# review_intelligence: sentiment
# ---------------------------------------------------------------------------

SENTIMENT_JSON = json.dumps(
    {
        "sentiment": "mixed",
        "score": 0.15,
        "themes": ["pacing", "characters"],
        "key_phrases": ["slow middle"],
        "complaints": ["slow middle act"],
        "praise": ["vivid heroine"],
    }
)


@pytest.mark.asyncio
async def test_sentiment_comes_from_the_factory_provider_and_records_cost_for_the_org(text_provider, usage, tenant_ctx):
    from app.modules.review_intelligence.sentiment import analyze_sentiment_llm

    text_provider.content = SENTIMENT_JSON
    org = uuid.uuid4()
    with tenant_ctx(org):
        result = await analyze_sentiment_llm(f"Great heroine, slow middle. {uuid.uuid4()}", 3.0)

    # "mixed" + "pacing" cannot come from the keyword fallback.
    assert result.sentiment.value == "mixed"
    assert result.themes == ["pacing", "characters"]
    assert result.complaints == ["slow middle act"]
    assert len(text_provider.requests) == 1
    assert "Star rating: 3.0/5" in text_provider.requests[0].prompt
    assert [u["org_id"] for u in usage["usage"]] == [str(org)]
    assert usage["usage"][0]["task_type"] == "review_sentiment"
    assert usage["usage"][0]["cost_usd"] > 0


@pytest.mark.asyncio
async def test_sentiment_without_a_key_uses_the_keyword_analysis_and_builds_no_provider(no_key):
    from app.modules.review_intelligence.sentiment import _keyword_sentiment, analyze_sentiment_llm

    text = "An amazing, wonderful book. Loved it."
    result = await analyze_sentiment_llm(text)
    assert result == _keyword_sentiment(text)
    assert no_key == []


@pytest.mark.asyncio
async def test_sentiment_falls_back_to_keywords_when_the_reply_is_not_json(text_provider, no_redis):
    from app.modules.review_intelligence.sentiment import _keyword_sentiment, analyze_sentiment_llm

    text_provider.content = "I think it is mostly positive."
    text = f"Loved it, a fantastic read {uuid.uuid4()}"
    assert await analyze_sentiment_llm(text) == _keyword_sentiment(text)


@pytest.mark.asyncio
async def test_sentiment_batch_shares_one_factory_service(text_provider, usage, monkeypatch, tenant_ctx):
    from app.modules.review_intelligence import sentiment

    built: list[int] = []
    real = factory.get_llm_service

    def counting(*args, **kwargs):
        built.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(factory, "get_llm_service", counting)
    text_provider.content = SENTIMENT_JSON
    with tenant_ctx(uuid.uuid4()):
        results = await sentiment.analyze_sentiment_batch(
            [{"text": f"review one {uuid.uuid4()}"}, {"body": f"review two {uuid.uuid4()}", "star_rating": 4.0}]
        )
    assert [r.sentiment.value for r in results] == ["mixed", "mixed"]
    assert len(built) == 1
    assert len(text_provider.requests) == 2
    assert len(usage["usage"]) == 2


@pytest.mark.asyncio
async def test_analyze_endpoint_records_sentiment_cost_for_the_callers_org(client, org_a, text_provider, usage):
    book = await client.post("/api/v1/books", json={"title": "Q03 Book"}, headers=org_a.headers)
    assert book.status_code in (200, 201), book.text
    book_id = book.json()["id"]
    created = await client.post(
        "/api/v1/reviews",
        json={"book_id": str(book_id), "body": f"Slow middle, vivid heroine {uuid.uuid4()}", "star_rating": 3},
        headers=org_a.headers,
    )
    assert created.status_code in (200, 201), created.text
    text_provider.content = SENTIMENT_JSON
    resp = await client.post("/api/v1/reviews/analyze", json={"book_id": str(book_id)}, headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["total_analyzed"] == 1
    assert resp.json()["sentiment_breakdown"]["mixed_count"] == 1
    assert [u["org_id"] for u in usage["usage"]] == [str(org_a.org_id)]


# ---------------------------------------------------------------------------
# review_intelligence: acquisition tips
# ---------------------------------------------------------------------------

TIPS_JSON = json.dumps(
    {
        "tips": [
            {
                "category": "Q03 Library outreach",
                "tip": "Pitch regional libraries",
                "effort_level": "medium",
                "expected_impact": "medium",
                "details": "Libraries review local authors.",
            }
        ],
        "estimated_review_potential": 42,
        "summary": "Go local first.",
    }
)


@pytest.mark.asyncio
async def test_acquisition_tips_endpoint_serves_factory_output_and_records_cost(client, org_a, text_provider, usage):
    text_provider.content = TIPS_JSON
    resp = await client.post(
        "/api/v1/reviews/acquisition/tips",
        json={"book_id": str(uuid.uuid4()), "genre": f"cozy mystery {uuid.uuid4().hex[:6]}"},
        headers=org_a.headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [t["category"] for t in body["tips"]] == ["Q03 Library outreach"]
    assert body["estimated_review_potential"] == 42
    assert [u["org_id"] for u in usage["usage"]] == [str(org_a.org_id)]
    assert usage["usage"][0]["task_type"] == "market_analysis"


@pytest.mark.asyncio
async def test_acquisition_tips_without_a_key_return_the_default_tips(no_key):
    from app.modules.review_intelligence.schemas import AcquisitionTipsRequest
    from app.modules.review_intelligence.service import _default_acquisition_tips, generate_acquisition_tips

    request = AcquisitionTipsRequest(book_id=uuid.uuid4(), current_review_count=3)
    assert await generate_acquisition_tips(request) == _default_acquisition_tips(request)
    assert no_key == []


# ---------------------------------------------------------------------------
# knowledge_vault
# ---------------------------------------------------------------------------

FACTS_JSON = json.dumps({"key_facts": "- Q03 fact", "tags": ["q03-tag", "research"], "credibility_score": 0.7})
SUMMARY_JSON = json.dumps({"summary": "Q03 summary.", "key_points": ["one"], "suggested_tags": ["q03"]})


async def _import_txt(client, org_a, extract_facts: bool = True):
    data = base64.b64encode(f"Lighthouses of Maine {uuid.uuid4()}".encode()).decode()
    return await client.post(
        "/api/v1/knowledge/import",
        json={"file_name": "maine.txt", "file_content_base64": data, "extract_facts": extract_facts},
        headers=org_a.headers,
    )


@pytest.mark.asyncio
async def test_import_extracts_facts_through_the_factory_and_records_cost(client, org_a, text_provider, usage):
    text_provider.content = FACTS_JSON
    resp = await _import_txt(client, org_a)
    assert resp.status_code == 201, resp.text
    assert resp.json()["tags"] == ["q03-tag", "research"]
    assert [u["org_id"] for u in usage["usage"]] == [str(org_a.org_id)]


@pytest.mark.asyncio
async def test_import_without_a_key_succeeds_without_facts(client, org_a, no_key):
    resp = await _import_txt(client, org_a)
    assert resp.status_code == 201, resp.text
    assert resp.json()["tags"] == []
    assert no_key == []


@pytest.mark.asyncio
async def test_summarize_serves_the_factory_summary_and_records_cost(client, org_a, text_provider, usage):
    imported = await _import_txt(client, org_a, extract_facts=False)
    assert imported.status_code == 201, imported.text
    text_provider.content = SUMMARY_JSON
    resp = await client.post(f"/api/v1/knowledge/{imported.json()['entry_id']}/summarize", headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["summary"] == "Q03 summary."
    assert resp.json()["suggested_tags"] == ["q03"]
    assert [u["org_id"] for u in usage["usage"]] == [str(org_a.org_id)]


@pytest.mark.asyncio
async def test_summarize_is_503_without_a_key(client, org_a, no_key):
    imported = await _import_txt(client, org_a, extract_facts=False)
    assert imported.status_code == 201, imported.text
    resp = await client.post(f"/api/v1/knowledge/{imported.json()['entry_id']}/summarize", headers=org_a.headers)
    assert resp.status_code == 503, resp.text
    assert "LLM_PROVIDER_NOT_CONFIGURED" in resp.text
    # The old code answered 200 with this placeholder as the "summary".
    assert "Summary could not be generated" not in resp.text


@pytest.mark.asyncio
async def test_summarize_is_503_when_the_provider_returns_nothing(client, org_a, text_provider, no_redis):
    imported = await _import_txt(client, org_a, extract_facts=False)
    text_provider.content = ""
    resp = await client.post(f"/api/v1/knowledge/{imported.json()['entry_id']}/summarize", headers=org_a.headers)
    assert resp.status_code == 503, resp.text
    assert "LLM_GENERATION_FAILED" in resp.text


@pytest.mark.asyncio
async def test_research_suggestions_come_from_the_factory(text_provider, usage, tenant_ctx):
    from app.modules.knowledge_vault.importer import suggest_research

    text_provider.content = json.dumps([{"topic": "Q03 topic", "reason": "gap", "search_query": "q03"}])
    org = uuid.uuid4()
    with tenant_ctx(org):
        suggestions = await suggest_research([f"tag-{uuid.uuid4()}"], ["Recent"])
    assert suggestions == [{"topic": "Q03 topic", "reason": "gap", "search_query": "q03"}]
    assert [u["org_id"] for u in usage["usage"]] == [str(org)]


@pytest.mark.asyncio
async def test_research_suggestions_raise_503_without_a_key(no_key):
    from app.modules.knowledge_vault.importer import suggest_research
    from app.modules.llm_orchestration.factory import LLMProviderNotConfiguredError

    with pytest.raises(LLMProviderNotConfiguredError) as info:
        await suggest_research(["tag"], ["Recent"])
    assert info.value.status_code == 503


# ---------------------------------------------------------------------------
# cover_design: images through factory.generate_image
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cover_image_comes_from_the_factory_and_charges_its_price_to_the_org(image_provider, usage, tenant_ctx):
    from app.modules.cover_design.generator import generate_cover_image
    from app.modules.cover_design.schemas import CoverDimensions

    org = uuid.uuid4()
    with tenant_ctx(org):
        result = await generate_cover_image(
            f"A lighthouse at dusk {uuid.uuid4()}", dimensions=CoverDimensions(width_px=1600, height_px=2560)
        )

    assert result["status"] == "success"
    assert result["image_url"] == FAKE_IMAGE_URL
    assert result["prompt_used"].startswith("revised: A lighthouse at dusk")
    request = image_provider.image_requests[0]
    assert (request.size, request.quality) == ("1024x1792", "hd")
    assert [(u["org_id"], u["model_id"], u["task_type"]) for u in usage["usage"]] == [
        (str(org), "dall-e-3", "image_generation")
    ]
    assert {"org_id": str(org), "cost_usd": 0.12} in usage["spend"]


@pytest.mark.asyncio
async def test_cover_image_without_a_key_is_an_error_result_and_no_provider_is_built(no_key):
    from app.modules.cover_design.generator import generate_cover_image

    result = await generate_cover_image("A lighthouse")
    assert result["status"] == "error"
    assert result["image_url"] is None
    assert "not configured" in result["error"]
    assert no_key == []


@pytest.mark.asyncio
async def test_cover_generate_endpoint_without_a_key_saves_a_failed_cover_not_a_fake_image(client, org_a, no_key):
    resp = await client.post(
        "/api/v1/covers/generate",
        json={"title": "Q03", "author_name": "A. Author", "genre": "thriller"},
        headers=org_a.headers,
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()["data"]
    assert data["status"] == "failed"
    assert data["image_url"] is None


@pytest.mark.asyncio
async def test_cover_generate_endpoint_completes_with_the_factory_image(client, org_a, image_provider, usage):
    resp = await client.post(
        "/api/v1/covers/generate",
        json={"title": f"Q03 {uuid.uuid4().hex[:6]}", "author_name": "A. Author", "genre": "thriller"},
        headers=org_a.headers,
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()["data"]
    assert (data["status"], data["image_url"]) == ("completed", FAKE_IMAGE_URL)
    assert [u["org_id"] for u in usage["usage"]] == [str(org_a.org_id)]


@pytest.mark.asyncio
async def test_specialty_illustration_without_a_key_is_503(no_key, monkeypatch):
    from app.modules.specialty.shared import image_gen

    monkeypatch.setattr(get_settings(), "IMAGE_PROVIDER", "openai")
    with pytest.raises(image_gen.SpecialtyImageNotConfiguredError) as info:
        await image_gen.generate_image("A fox in a hat")
    assert info.value.status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("auth", "authentication failed"),
        ("rate_limit", "Rate limit"),
        ("rejected", "rejected"),
        ("api", "API error"),
    ],
)
async def test_cover_image_provider_errors_become_error_results(image_provider, no_redis, monkeypatch, kind, expected):
    from app.modules.cover_design.generator import generate_cover_image

    async def failing(request):
        raise ImageGenerationError(kind, "boom")

    monkeypatch.setattr(image_provider, "generate_image", failing)
    result = await generate_cover_image("A lighthouse")
    assert result["status"] == "error"
    assert result["image_url"] is None
    assert expected in result["error"]


# ---------------------------------------------------------------------------
# factory.generate_image + provider image method
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generate_image_with_only_a_text_provider_is_503(text_provider):
    with pytest.raises(factory.ImageProviderNotConfiguredError) as info:
        await factory.generate_image("A lighthouse")
    assert info.value.status_code == 503


@pytest.mark.asyncio
async def test_text_only_providers_raise_unsupported_for_images():
    with pytest.raises(ImageGenerationUnsupportedError, match="anthropic"):
        await FakeTextProvider().generate_image(ImageRequest(prompt="x"))


@pytest.mark.asyncio
async def test_generate_image_refuses_when_the_org_budget_cannot_pay(image_provider, no_redis):
    tracker = CostTracker()
    org = str(uuid.uuid4())
    tracker.set_budget(org, 0.05)
    with pytest.raises(factory.LLMGenerationFailedError):
        await factory.generate_image("A lighthouse", quality="hd", org_id=org, cost_tracker=tracker)
    assert image_provider.image_requests == []


def test_image_price_table():
    assert factory.image_cost_usd("dall-e-3", "hd", "1792x1024") == 0.12
    assert factory.image_cost_usd("dall-e-3", "standard", "1024x1024") == 0.04
    assert factory.image_cost_usd("unknown-model", "hd", "1024x1024") == 0.0


def _openai_provider_with(images_generate: AsyncMock):
    from app.modules.llm_orchestration.providers.openai import OpenAIProvider

    provider = OpenAIProvider(api_key="sk-q03-unit")
    provider._client = MagicMock()
    provider._client.images.generate = images_generate
    return provider


@pytest.mark.asyncio
async def test_openai_provider_generates_an_image():
    datum = MagicMock(url=FAKE_IMAGE_URL, revised_prompt="better prompt")
    call = AsyncMock(return_value=MagicMock(data=[datum]))
    provider = _openai_provider_with(call)
    image = await provider.generate_image(ImageRequest(prompt="A fox", size="1024x1792", quality="hd"))
    assert (image.url, image.revised_prompt, image.model_id) == (FAKE_IMAGE_URL, "better prompt", "dall-e-3")
    assert call.await_args.kwargs == {
        "model": "dall-e-3",
        "prompt": "A fox",
        "size": "1024x1792",
        "quality": "hd",
        "n": 1,
    }


@pytest.mark.asyncio
async def test_openai_provider_never_returns_an_empty_image():
    provider = _openai_provider_with(AsyncMock(return_value=MagicMock(data=[MagicMock(url=None)])))
    with pytest.raises(ImageGenerationError) as info:
        await provider.generate_image(ImageRequest(prompt="A fox"))
    assert info.value.kind == "api"


@pytest.mark.asyncio
async def test_openai_provider_maps_sdk_errors_to_provider_neutral_kinds():
    import httpx
    import openai

    req = httpx.Request("POST", "https://api.openai.test/v1/images/generations")

    def status_error(cls, code):
        return cls("bad", response=httpx.Response(code, request=req), body=None)

    cases = [
        (status_error(openai.AuthenticationError, 401), "auth"),
        (status_error(openai.RateLimitError, 429), "rate_limit"),
        (status_error(openai.BadRequestError, 400), "rejected"),
        (openai.APIConnectionError(request=req), "api"),
    ]
    for exc, kind in cases:
        provider = _openai_provider_with(AsyncMock(side_effect=exc))
        with pytest.raises(ImageGenerationError) as info:
            await provider.generate_image(ImageRequest(prompt="A fox"))
        assert info.value.kind == kind


# ---------------------------------------------------------------------------
# No direct SDK client construction anywhere in app/ outside the providers
# ---------------------------------------------------------------------------

SDK_MODULES = {"anthropic", "openai"}
SDK_CLIENTS = {"Anthropic", "AsyncAnthropic", "OpenAI", "AsyncOpenAI", "AzureOpenAI", "AsyncAzureOpenAI"}


def _sdk_violations(source: str, rel: str) -> list[str]:
    tree = ast.parse(source)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in SDK_MODULES:
                    found.append(f"{rel}:{node.lineno} imports {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in SDK_MODULES:
                found.append(f"{rel}:{node.lineno} imports from {node.module}")
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name in SDK_CLIENTS:
                found.append(f"{rel}:{node.lineno} constructs {name}()")
    return found


def test_no_llm_sdk_client_outside_the_provider_modules():
    violations: list[str] = []
    scanned = 0
    for path in sorted(APP.rglob("*.py")):
        if PROVIDERS_DIR in path.parents:
            continue
        scanned += 1
        violations.extend(_sdk_violations(path.read_text(encoding="utf-8"), path.relative_to(BACKEND).as_posix()))
    assert scanned > 100  # the walk really covered app/
    assert violations == [], "LLM SDK used outside llm_orchestration/providers:\n" + "\n".join(violations)


def test_the_scan_catches_a_direct_client():
    found = _sdk_violations(
        "import anthropic\nfrom openai import AsyncOpenAI\nclient = anthropic.AsyncAnthropic(api_key='x')\n",
        "probe.py",
    )
    assert any("imports anthropic" in f for f in found)
    assert any("imports from openai" in f for f in found)
    assert any("constructs AsyncAnthropic()" in f for f in found)
