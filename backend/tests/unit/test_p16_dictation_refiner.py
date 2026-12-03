"""P-16: the dictation refiner goes through the LLM provider factory.

Before: it built a bare ``LLMOrchestrator()`` with no providers, so the LLM
step never ran, and the response could not tell a reader whether AI or a regex
did the work (and reported a fixed 0.85 style score). Now:

* with a provider (a fake here) the factory's ``generate_text`` does stages 1-6;
* with no key, the regex cleanup runs and the result says so;
* the API response carries ``refinement_method`` / ``ai_refined`` / ``notice``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest

from app.modules.dictation.schemas import RefineTextRequest
from app.modules.llm_orchestration.cache import SemanticCache
from app.modules.llm_orchestration.providers.base import (
    BaseLLMProvider,
    LLMRequest,
    LLMResponse,
    LLMStreamChunk,
)
from app.modules.llm_orchestration.router_config import ProviderName, TaskType
from app.modules.llm_orchestration.service import LLMOrchestrationService
from app.services.voiceforge.dictation_refiner import (
    FALLBACK_GENERATION_FAILED,
    FALLBACK_NOT_CONFIGURED,
    DictationRefiner,
)

RAW = "um so i went to the the store period uh it was closed"


class FakeProvider(BaseLLMProvider):
    """Returns canned content and records the prompts. No network."""

    def __init__(self, name: str, content: str) -> None:
        self._name = name
        self.content = content
        self.requests: list[LLMRequest] = []

    @property
    def provider_name(self) -> str:
        return self._name

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(
            model_id=request.model_id,
            content=self.content,
            input_tokens=5,
            output_tokens=5,
            total_tokens=10,
            finish_reason="end_turn" if self.content else "error",
        )

    async def generate_stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamChunk]:  # type: ignore[override]
        yield LLMStreamChunk(delta=self.content)

    async def health_check(self) -> bool:
        return True


def _service(provider: BaseLLMProvider) -> LLMOrchestrationService:
    return LLMOrchestrationService(
        providers={ProviderName.ANTHROPIC: provider},
        cache=SemanticCache(ttl_overrides=dict.fromkeys(TaskType, 0)),
    )


def _no_keys(monkeypatch):
    from app.modules.llm_orchestration import factory

    monkeypatch.setattr(
        factory,
        "get_settings",
        lambda: SimpleNamespace(ANTHROPIC_API_KEY="YOUR_ANTHROPIC_API_KEY_HERE", OPENAI_API_KEY=""),
    )


@pytest.mark.asyncio
async def test_refiner_uses_the_factory_provider():
    provider = FakeProvider("anthropic", "So I went to the store. It was closed.")
    refiner = DictationRefiner(service=_service(provider))

    result = await refiner.refine_transcript(RAW)

    assert result.refined_text == "So I went to the store. It was closed."
    assert result.method == "llm"
    assert result.fallback_reason is None
    assert len(provider.requests) == 1
    assert RAW in provider.requests[0].prompt


@pytest.mark.asyncio
async def test_refiner_without_a_key_falls_back_and_says_so(monkeypatch):
    _no_keys(monkeypatch)
    refiner = DictationRefiner()

    result = await refiner.refine_transcript(RAW)

    assert result.method == "regex_fallback"
    assert result.fallback_reason == FALLBACK_NOT_CONFIGURED
    words = result.refined_text.lower().split()
    assert "um" not in words and "uh" not in words
    assert "store." in result.refined_text.lower()
    assert result.style_match_score is None


@pytest.mark.asyncio
async def test_refiner_with_empty_provider_output_falls_back():
    refiner = DictationRefiner(service=_service(FakeProvider("anthropic", "")))
    result = await refiner.refine_transcript(RAW)
    assert result.method == "regex_fallback"
    assert result.fallback_reason == FALLBACK_GENERATION_FAILED


@pytest.mark.asyncio
async def test_style_is_applied_through_the_factory_and_never_scored():
    provider = FakeProvider("anthropic", "Styled text.")
    refiner = DictationRefiner(service=_service(provider))

    result = await refiner.refine_transcript(RAW, style_profile_id="profile-1")

    assert result.style_applied is True
    assert result.refined_text == "Styled text."
    assert len(provider.requests) == 2
    assert result.style_match_score is None


@pytest.mark.asyncio
async def test_no_style_pass_when_the_cleanup_fell_back(monkeypatch):
    _no_keys(monkeypatch)
    result = await DictationRefiner().refine_transcript(RAW, style_profile_id="profile-1")
    assert result.method == "regex_fallback"
    assert result.style_applied is False


@pytest.mark.asyncio
async def test_refine_text_response_reports_the_fallback(monkeypatch):
    from app.modules.dictation.service import refine_text

    _no_keys(monkeypatch)
    response = await refine_text(RefineTextRequest(text=RAW))

    assert response.refinement_method == "regex_fallback"
    assert response.ai_refined is False
    assert response.notice == FALLBACK_NOT_CONFIGURED


@pytest.mark.asyncio
async def test_refine_text_response_reports_ai(monkeypatch):
    from app.modules.dictation import service as dictation_service
    from app.services.voiceforge import dictation_refiner

    provider = FakeProvider("anthropic", "Clean text.")
    original = dictation_refiner.DictationRefiner

    monkeypatch.setattr(
        dictation_refiner,
        "DictationRefiner",
        lambda: original(service=_service(provider)),
    )
    response = await dictation_service.refine_text(RefineTextRequest(text=RAW))

    assert response.refined_text == "Clean text."
    assert response.refinement_method == "llm"
    assert response.ai_refined is True
    assert response.notice is None


@pytest.mark.asyncio
async def test_refine_text_response_carries_the_word_diff(monkeypatch):
    from app.modules.dictation.service import refine_text

    _no_keys(monkeypatch)
    response = await refine_text(RefineTextRequest(text="um hello world"))

    kinds = {seg.type for seg in response.diff}
    assert "removed" in kinds or "changed" in kinds
    assert any(seg.original_text.startswith("um") for seg in response.diff)
