"""FX-06: LLM providers are registered from configured keys, and never silently empty.

Before FX-06 every specialty service built a bare ``LLMOrchestrationService()``
with no providers. The orchestrator skipped every model and returned "", and
the services stored and returned that "" with a 200. These tests pin:

* the factory registers a provider exactly when its key is configured;
* the orchestrator routes to the registered provider;
* no provider -> a typed 503 error, never an empty string;
* providers that return nothing -> a typed 503 error, never an empty string.

No network: every provider here is a fake, and the default factories are only
used to construct SDK clients with a fake key (construction makes no call).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest

from app.core.exceptions import AppException
from app.modules.llm_orchestration import factory
from app.modules.llm_orchestration.cache import SemanticCache
from app.modules.llm_orchestration.factory import (
    ImageGenerationNotConfiguredError,
    LLMGenerationFailedError,
    LLMProviderNotConfiguredError,
    build_default_providers,
    generate_text,
    get_llm_service,
    is_configured_api_key,
)
from app.modules.llm_orchestration.providers.base import (
    BaseLLMProvider,
    LLMRequest,
    LLMResponse,
    LLMStreamChunk,
)
from app.modules.llm_orchestration.router_config import ModelID, ProviderName, TaskType
from app.modules.llm_orchestration.schemas import TaskTypeEnum
from app.modules.llm_orchestration.service import LLMOrchestrationService

PLACEHOLDER_ANTHROPIC = "YOUR_ANTHROPIC_API_KEY_HERE"
PLACEHOLDER_OPENAI = "YOUR_OPENAI_API_KEY_HERE"


class FakeProvider(BaseLLMProvider):
    """Records requests and returns canned content. Makes no network call."""

    def __init__(self, name: str, content: str = "fake generated text", api_key: str = "") -> None:
        self._name = name
        self.content = content
        self.api_key = api_key
        self.requests: list[LLMRequest] = []

    @property
    def provider_name(self) -> str:
        return self._name

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(
            model_id=request.model_id,
            content=self.content,
            input_tokens=10,
            output_tokens=20,
            total_tokens=30,
            finish_reason="end_turn" if self.content else "error",
        )

    async def generate_stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamChunk]:  # type: ignore[override]
        yield LLMStreamChunk(delta=self.content)

    async def health_check(self) -> bool:
        return True


def _service(providers: dict[ProviderName, BaseLLMProvider] | None = None) -> LLMOrchestrationService:
    """A service whose cache never stores anything (no Redis writes from tests)."""
    return LLMOrchestrationService(
        providers=providers,
        cache=SemanticCache(ttl_overrides=dict.fromkeys(TaskType, 0)),
    )


def _settings(anthropic: str = PLACEHOLDER_ANTHROPIC, openai: str = PLACEHOLDER_OPENAI) -> SimpleNamespace:
    return SimpleNamespace(ANTHROPIC_API_KEY=anthropic, OPENAI_API_KEY=openai)


def _recording_factories(built: dict[ProviderName, FakeProvider]):
    def make(name: ProviderName):
        def _build(api_key: str) -> BaseLLMProvider:
            provider = FakeProvider(name.value, api_key=api_key)
            built[name] = provider
            return provider

        return _build

    return {ProviderName.ANTHROPIC: make(ProviderName.ANTHROPIC), ProviderName.OPENAI: make(ProviderName.OPENAI)}


# ---------------------------------------------------------------------------
# Key detection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "   ", PLACEHOLDER_ANTHROPIC, PLACEHOLDER_OPENAI])
def test_unconfigured_key_values_are_rejected(value):
    assert is_configured_api_key(value) is False


@pytest.mark.parametrize("value", ["sk-ant-fake-key", "sk-fake-openai"])
def test_real_looking_keys_are_accepted(value):
    assert is_configured_api_key(value) is True


# ---------------------------------------------------------------------------
# build_default_providers
# ---------------------------------------------------------------------------


def test_factory_registers_anthropic_when_its_key_is_set():
    built: dict[ProviderName, FakeProvider] = {}
    providers = build_default_providers(_settings(anthropic="sk-ant-fake-key"), factories=_recording_factories(built))

    assert set(providers) == {ProviderName.ANTHROPIC}
    assert built[ProviderName.ANTHROPIC].api_key == "sk-ant-fake-key"


def test_factory_registers_both_when_both_keys_are_set():
    built: dict[ProviderName, FakeProvider] = {}
    providers = build_default_providers(
        _settings(anthropic="sk-ant-fake-key", openai="sk-fake-openai"), factories=_recording_factories(built)
    )

    assert set(providers) == {ProviderName.ANTHROPIC, ProviderName.OPENAI}
    assert built[ProviderName.OPENAI].api_key == "sk-fake-openai"


def test_factory_registers_nothing_when_keys_are_placeholders_or_empty():
    built: dict[ProviderName, FakeProvider] = {}
    assert build_default_providers(_settings(), factories=_recording_factories(built)) == {}
    assert build_default_providers(_settings(anthropic="", openai=""), factories=_recording_factories(built)) == {}
    assert built == {}


def test_default_factories_build_the_real_provider_classes_without_network():
    from app.modules.llm_orchestration.providers.anthropic import AnthropicProvider
    from app.modules.llm_orchestration.providers.openai import OpenAIProvider

    providers = build_default_providers(_settings(anthropic="sk-ant-fake-key", openai="sk-fake-openai"))

    assert isinstance(providers[ProviderName.ANTHROPIC], AnthropicProvider)
    assert isinstance(providers[ProviderName.OPENAI], OpenAIProvider)


# ---------------------------------------------------------------------------
# get_llm_service
# ---------------------------------------------------------------------------


def test_get_llm_service_without_keys_raises_a_503():
    with pytest.raises(LLMProviderNotConfiguredError) as exc_info:
        get_llm_service(_settings())

    err = exc_info.value
    assert isinstance(err, AppException)
    assert err.status_code == 503
    assert err.code == "LLM_PROVIDER_NOT_CONFIGURED"
    assert "ANTHROPIC_API_KEY" in err.message


def test_get_llm_service_registers_configured_providers():
    built: dict[ProviderName, FakeProvider] = {}
    svc = get_llm_service(_settings(anthropic="sk-ant-fake-key"), factories=_recording_factories(built))

    assert svc.registered_providers == frozenset({ProviderName.ANTHROPIC})
    assert svc.can_serve("long_form_writing") is True


# ---------------------------------------------------------------------------
# Orchestrator routing + generate_text
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_orchestrator_routes_to_the_registered_provider():
    anthropic = FakeProvider("anthropic", content="Once upon a time, a fox.")
    svc = _service({ProviderName.ANTHROPIC: anthropic})

    text = await generate_text("Write a story", system_prompt="be kind", max_tokens=123, service=svc)

    assert text == "Once upon a time, a fox."
    assert len(anthropic.requests) == 1
    request = anthropic.requests[0]
    assert request.model_id == ModelID.CLAUDE_OPUS.value
    assert request.max_tokens == 123
    assert request.system_prompt == "be kind"


@pytest.mark.asyncio
async def test_generate_text_falls_back_to_openai_where_the_route_allows_it():
    openai = FakeProvider("openai", content="Short, punchy blurb copy for the back cover.")
    svc = _service({ProviderName.OPENAI: openai})

    text = await generate_text("blurb", task_type=TaskTypeEnum.BLURB_AD_COPY, service=svc)

    assert text == "Short, punchy blurb copy for the back cover."
    assert openai.requests[0].model_id == ModelID.GPT_4.value


@pytest.mark.asyncio
async def test_generate_text_refuses_when_no_registered_provider_serves_the_task():
    # LONG_FORM_WRITING routes only to Claude models; an OpenAI-only setup
    # used to skip every model and return "".
    openai = FakeProvider("openai")
    svc = _service({ProviderName.OPENAI: openai})

    with pytest.raises(LLMProviderNotConfiguredError) as exc_info:
        await generate_text("Write a story", service=svc)

    assert "long_form_writing" in exc_info.value.message
    assert openai.requests == []


@pytest.mark.asyncio
async def test_generate_text_with_a_bare_service_refuses_instead_of_returning_empty():
    with pytest.raises(LLMProviderNotConfiguredError):
        await generate_text("Write a story", service=_service())


@pytest.mark.asyncio
async def test_generate_text_raises_when_providers_return_nothing():
    svc = _service({ProviderName.ANTHROPIC: FakeProvider("anthropic", content="")})

    with pytest.raises(LLMGenerationFailedError) as exc_info:
        await generate_text("Write a story", service=svc)

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "LLM_GENERATION_FAILED"
    assert "all_models_failed" in exc_info.value.message


@pytest.mark.asyncio
async def test_generate_text_uses_the_configured_settings_by_default(monkeypatch):
    built: dict[ProviderName, FakeProvider] = {}
    monkeypatch.setattr(factory, "get_settings", lambda: _settings(anthropic="sk-ant-fake-key"))
    for name, build in _recording_factories(built).items():
        monkeypatch.setitem(factory.DEFAULT_PROVIDER_FACTORIES, name, build)

    text = await generate_text("Write a story")

    assert text == "fake generated text"
    assert len(built[ProviderName.ANTHROPIC].requests) == 1


@pytest.mark.asyncio
async def test_generate_text_without_keys_raises_by_default(monkeypatch):
    monkeypatch.setattr(factory, "get_settings", lambda: _settings())

    with pytest.raises(LLMProviderNotConfiguredError):
        await generate_text("Write a story")


def test_image_generation_error_is_a_503():
    err = ImageGenerationNotConfiguredError()
    assert err.status_code == 503
    assert err.code == "IMAGE_GENERATION_NOT_CONFIGURED"


# ---------------------------------------------------------------------------
# Current model IDs + Anthropic request shape
# ---------------------------------------------------------------------------


def test_claude_routes_use_current_model_ids():
    assert ModelID.CLAUDE_OPUS.value == "claude-opus-5-5"
    assert ModelID.CLAUDE_SONNET.value == "claude-sonnet-5-5"
    assert ModelID.CLAUDE_HAIKU.value == "claude-haiku-5-5"


def test_current_claude_models_are_priced():
    from app.modules.llm_orchestration.cost_tracker import MODEL_PRICING

    for model in (ModelID.CLAUDE_OPUS, ModelID.CLAUDE_SONNET, ModelID.CLAUDE_HAIKU):
        assert MODEL_PRICING[model.value].input_cost_per_1k > 0
    # Legacy dated IDs still carried by stored agent configs keep a price.
    assert "claude-sonnet-4-5-20250929" in MODEL_PRICING


def test_anthropic_request_omits_sampling_params_for_current_models():
    from app.modules.llm_orchestration.providers.anthropic import AnthropicProvider

    kwargs = AnthropicProvider._build_kwargs(LLMRequest(prompt="hi", model_id="claude-opus-5-5", system_prompt="sys"))
    assert "temperature" not in kwargs
    assert "top_p" not in kwargs
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["system"] == "sys"


def test_anthropic_request_keeps_sampling_params_for_legacy_models():
    from app.modules.llm_orchestration.providers.anthropic import AnthropicProvider

    kwargs = AnthropicProvider._build_kwargs(
        LLMRequest(prompt="hi", model_id="claude-sonnet-4-5-20250929", temperature=0.2)
    )
    assert kwargs["temperature"] == 0.2
    assert kwargs["top_p"] == 1.0


# ---------------------------------------------------------------------------
# Specialty services: their LLM helper never returns empty content
# ---------------------------------------------------------------------------

SPECIALTY_SERVICES = [
    "app.modules.specialty.childrens.service",
    "app.modules.specialty.comic.service",
    "app.modules.specialty.cookbook.service",
    "app.modules.specialty.puzzles.service",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("module_path", SPECIALTY_SERVICES)
async def test_specialty_llm_helper_returns_the_provider_content(monkeypatch, module_path):
    import importlib

    module = importlib.import_module(module_path)
    built: dict[ProviderName, FakeProvider] = {}
    monkeypatch.setattr(factory, "get_settings", lambda: _settings(anthropic="sk-ant-fake-key"))
    for name, build in _recording_factories(built).items():
        monkeypatch.setitem(factory.DEFAULT_PROVIDER_FACTORIES, name, build)

    text = await module._llm_generate("Write something", system_prompt="sys", max_tokens=321)

    assert text == "fake generated text"
    assert built[ProviderName.ANTHROPIC].requests[0].max_tokens == 321


@pytest.mark.asyncio
@pytest.mark.parametrize("module_path", SPECIALTY_SERVICES)
async def test_specialty_llm_helper_raises_503_without_a_provider(monkeypatch, module_path):
    import importlib

    module = importlib.import_module(module_path)
    monkeypatch.setattr(factory, "get_settings", lambda: _settings())

    with pytest.raises(LLMProviderNotConfiguredError):
        await module._llm_generate("Write something")


@pytest.mark.asyncio
@pytest.mark.parametrize("module_path", SPECIALTY_SERVICES[:2])
async def test_specialty_image_helper_refuses_instead_of_returning_an_empty_url(monkeypatch, module_path):
    import importlib

    from app.modules.cover_design import generator

    module = importlib.import_module(module_path)
    # Even with a text provider configured: a text model cannot make an image.
    # P-13 replaced the always-refusing stub with the shared image path
    # (cover_design's DALL-E generator); with no OpenAI key it still refuses
    # with the same 503 code instead of storing an empty URL.
    monkeypatch.setattr(factory, "get_settings", lambda: _settings(anthropic="sk-ant-fake-key"))

    async def no_openai_key(prompt, dimensions=None, **_kw):
        return {"status": "error", "image_url": None, "error": "OPENAI_API_KEY is not configured."}

    monkeypatch.setattr(generator, "generate_cover_image", no_openai_key)
    monkeypatch.setattr(module.image_gen, "_provider_enabled", lambda: True)

    with pytest.raises(module.image_gen.SpecialtyImageNotConfiguredError) as exc:
        await module.image_gen.generate_image("a fox in a hat")
    assert exc.value.code == "IMAGE_GENERATION_NOT_CONFIGURED"
