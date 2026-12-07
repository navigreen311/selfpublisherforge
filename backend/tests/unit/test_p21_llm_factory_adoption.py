"""P-21: the remaining direct LLM callers go through llm_orchestration.factory.

chrome_extension built a bare ``LLMOrchestrationService()`` (no providers, so
it always got empty content and quietly returned no LLM keywords),
style_cloning constructed ``AnthropicProvider()`` itself, and the Writing
Studio generator built raw ``anthropic``/``openai`` SDK clients, so its
streaming and sync generation had no routing, no budget check and recorded no
cost. Every one now gets its providers from the shared factory: a fake
provider registered there serves them, no key means 503, and the org's usage
is recorded.

No SDK client and no network are involved: the fake provider replaces the
factory's Anthropic constructor, and Redis is switched off for the cache and
the cost tracker so nothing outside the process is touched.
"""

from __future__ import annotations

import ast
import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from app.config import get_settings
from app.modules.llm_orchestration import factory
from app.modules.llm_orchestration.cache import SemanticCache
from app.modules.llm_orchestration.cost_tracker import CostTracker
from app.modules.llm_orchestration.providers.base import (
    BaseLLMProvider,
    LLMRequest,
    LLMResponse,
    LLMStreamChunk,
)
from app.modules.llm_orchestration.router_config import ProviderName

BACKEND = Path(__file__).resolve().parents[2]
MODULES = BACKEND / "app" / "modules"

FAKE_TEXT = "The lighthouse keeper counted ships until the fog came in."
STREAM_DELTAS = ["The lighthouse ", "keeper counted ", "ships."]
INPUT_TOKENS = 120
OUTPUT_TOKENS = 45


class FakeProvider(BaseLLMProvider):
    """Stands in for AnthropicProvider; records every request it serves."""

    def __init__(self, content: str = FAKE_TEXT) -> None:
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
            finish_reason="end_turn",
        )

    async def generate_stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamChunk]:  # type: ignore[override]
        self.requests.append(request)
        # Same shape as AnthropicProvider: input tokens on message_start,
        # text deltas, output tokens on the closing message_delta.
        yield LLMStreamChunk(delta="", input_tokens=INPUT_TOKENS, model_id=request.model_id)
        for delta in STREAM_DELTAS:
            yield LLMStreamChunk(delta=delta, model_id=request.model_id)
        yield LLMStreamChunk(delta="", output_tokens=OUTPUT_TOKENS, finish_reason="end_turn", model_id=request.model_id)

    async def health_check(self) -> bool:
        return True


async def _no_redis(self: Any) -> None:
    return None


@pytest.fixture
def no_redis(monkeypatch):
    monkeypatch.setattr(SemanticCache, "_get_redis", _no_redis)
    monkeypatch.setattr(CostTracker, "_get_redis", _no_redis)


@pytest.fixture
def usage(monkeypatch, no_redis) -> list[dict[str, Any]]:
    """Every CostTracker.record_usage call, with the cost it computed."""
    calls: list[dict[str, Any]] = []
    original = CostTracker.record_usage

    async def spy(self, org_id, model_id, task_type, input_tokens, output_tokens):
        record = await original(
            self,
            org_id=org_id,
            model_id=model_id,
            task_type=task_type,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        calls.append(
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

    monkeypatch.setattr(CostTracker, "record_usage", spy)
    return calls


@pytest.fixture
def fake_provider(monkeypatch, no_redis) -> FakeProvider:
    """A configured Anthropic key whose provider is the fake, via the real factory."""
    from app.modules.ai_writing import generator

    provider = FakeProvider()
    # generator.settings is bound at import; another test may have cleared the
    # get_settings() cache since, so patch both objects.
    for s in {id(get_settings()): get_settings(), id(generator.settings): generator.settings}.values():
        monkeypatch.setattr(s, "ANTHROPIC_API_KEY", "sk-ant-p21-test")
        monkeypatch.setattr(s, "OPENAI_API_KEY", "")
    monkeypatch.setattr(generator, "_sdk_installed", lambda name: True)
    monkeypatch.setitem(factory.DEFAULT_PROVIDER_FACTORIES, ProviderName.ANTHROPIC, lambda key: provider)
    return provider


@pytest.fixture
def no_key(monkeypatch, no_redis) -> None:
    from app.modules.ai_writing import generator

    for s in {id(get_settings()): get_settings(), id(generator.settings): generator.settings}.values():
        monkeypatch.setattr(s, "ANTHROPIC_API_KEY", "")
        monkeypatch.setattr(s, "OPENAI_API_KEY", "YOUR_OPENAI_API_KEY_HERE")


def _sse_events(body: str) -> list[dict[str, Any]]:
    return [json.loads(line[len("data: ") :]) for line in body.splitlines() if line.startswith("data: ")]


# ---------------------------------------------------------------------------
# chrome_extension
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chrome_extension_keywords_come_from_the_factory_provider_and_record_cost(fake_provider, usage):
    from app.modules.chrome_extension.service import _generate_related_keywords_via_llm

    fake_provider.content = json.dumps(
        [
            {"keyword": "billionaire romance", "volume": "high", "relevance": 0.9},
            {"keyword": "secret baby romance", "volume": "low", "relevance": 0.6},
        ]
    )
    org = uuid.uuid4()
    keywords = await _generate_related_keywords_via_llm([f"romance-{uuid.uuid4()}"], org)

    assert [k.keyword for k in keywords] == ["billionaire romance", "secret baby romance"]
    assert {k.source for k in keywords} == {"llm"}
    assert len(fake_provider.requests) == 1
    assert len(usage) == 1
    assert usage[0]["org_id"] == str(org)
    assert usage[0]["task_type"] == "market_analysis"
    assert usage[0]["cost_usd"] > 0


@pytest.mark.asyncio
async def test_chrome_extension_keywords_raise_503_without_a_key(no_key):
    from app.modules.chrome_extension.service import _generate_related_keywords_via_llm
    from app.modules.llm_orchestration.factory import LLMProviderNotConfiguredError

    with pytest.raises(LLMProviderNotConfiguredError) as info:
        await _generate_related_keywords_via_llm(["romance"], uuid.uuid4())
    assert info.value.status_code == 503


@pytest.mark.asyncio
async def test_quick_research_returns_llm_keywords_and_records_cost_for_the_callers_org(
    client, org_a, fake_provider, usage
):
    fake_provider.content = json.dumps([{"keyword": "enemies to lovers", "volume": "high", "relevance": 0.8}])
    resp = await client.get(
        f"/api/v1/extension/quick-research?keywords=romance-{uuid.uuid4().hex[:8]}",
        headers=org_a.headers,
    )
    assert resp.status_code == 200, resp.text
    related = resp.json()["data"]["related_keywords"]
    assert {"keyword": "enemies to lovers", "source": "llm"}.items() <= related[0].items()
    assert [u["org_id"] for u in usage] == [str(org_a.org_id)]


@pytest.mark.asyncio
async def test_quick_research_with_keywords_is_503_without_a_key(client, org_a, no_key):
    resp = await client.get("/api/v1/extension/quick-research?keywords=romance", headers=org_a.headers)
    assert resp.status_code == 503, resp.text
    assert "LLM_PROVIDER_NOT_CONFIGURED" in resp.text


# ---------------------------------------------------------------------------
# style_cloning
# ---------------------------------------------------------------------------

STYLE_SAMPLE = (
    "The morning light crept through the curtains, casting long shadows across the wooden floor. "
    "She sat at the kitchen table, her fingers wrapped around a mug of coffee that had long since gone cold. "
    "Outside, the world was waking up. Birds sang. Cars hummed along the distant highway. "
    "But inside this small house, time seemed to stand still. She thought about the letter. "
    "The one that had arrived yesterday, unopened, now sitting on the counter like an accusation. "
    "What would it say? Did she even want to know? The questions circled her mind like vultures."
)


async def _analyzed_profile(client, org_a) -> str:
    resp = await client.post(
        "/api/v1/style-profiles",
        json={"name": f"P21 {uuid.uuid4().hex[:6]}", "sample_texts": [STYLE_SAMPLE]},
        headers=org_a.headers,
    )
    assert resp.status_code in (200, 201), resp.text
    return str(resp.json()["id"])


@pytest.mark.asyncio
async def test_style_sample_is_generated_by_the_factory_provider_and_records_cost(client, org_a, fake_provider, usage):
    profile_id = await _analyzed_profile(client, org_a)
    resp = await client.post(
        f"/api/v1/style-profiles/{profile_id}/generate-sample",
        json={"prompt": f"Write about a lighthouse. {uuid.uuid4()}", "max_words": 100},
        headers=org_a.headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["generated_text"] == FAKE_TEXT
    # The style card reached the provider as the system prompt.
    assert "ghostwriter" in (fake_provider.requests[-1].system_prompt or "")
    assert usage and {u["org_id"] for u in usage} == {str(org_a.org_id)}
    assert usage[-1]["cost_usd"] > 0


@pytest.mark.asyncio
async def test_style_sample_is_503_without_a_key(client, org_a, no_key):
    profile_id = await _analyzed_profile(client, org_a)
    resp = await client.post(
        f"/api/v1/style-profiles/{profile_id}/generate-sample",
        json={"prompt": "Write about a lighthouse.", "max_words": 100},
        headers=org_a.headers,
    )
    assert resp.status_code == 503, resp.text
    assert "LLM_PROVIDER_NOT_CONFIGURED" in resp.text


# ---------------------------------------------------------------------------
# ai_writing generator
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generator_sync_call_uses_the_factory_and_records_cost_for_the_org(fake_provider, usage, tenant_ctx):
    from app.modules.ai_writing import generator

    org = uuid.uuid4()
    meta: dict[str, Any] = {}
    with tenant_ctx(org):
        text = await generator._call_llm(
            [{"role": "system", "content": "Be brief."}, {"role": "user", "content": f"Go {uuid.uuid4()}"}],
            "auto",
            meta=meta,
        )

    assert text == FAKE_TEXT
    assert fake_provider.requests[0].system_prompt == "Be brief."
    assert meta["model_id"] == fake_provider.requests[-1].model_id
    assert len(usage) == 1
    assert usage[0]["org_id"] == str(org)
    assert (usage[0]["input_tokens"], usage[0]["output_tokens"]) == (INPUT_TOKENS, OUTPUT_TOKENS)
    assert usage[0]["cost_usd"] > 0


@pytest.mark.asyncio
async def test_generator_stream_streams_chunks_and_records_their_tokens_for_the_org(fake_provider, usage, tenant_ctx):
    from app.modules.ai_writing import generator
    from app.modules.ai_writing.schemas import GenerateRequest

    org = uuid.uuid4()
    request = GenerateRequest(generation_type="chapter", project_id=uuid.uuid4(), instructions=f"x {uuid.uuid4()}")
    with tenant_ctx(org):
        events = [e async for e in generator.generate_stream(request)]

    tokens = [json.loads(e.split("data: ", 1)[1])["text"] for e in events if e.startswith("event: token")]
    assert tokens == STREAM_DELTAS  # one event per provider chunk, in order
    complete = json.loads(next(e for e in events if e.startswith("event: complete")).split("data: ", 1)[1])
    assert complete["content"] == "".join(STREAM_DELTAS)
    assert complete["model_used"] == fake_provider.requests[0].model_id
    assert len(usage) == 1
    assert usage[0]["org_id"] == str(org)
    assert usage[0]["task_type"] == "long_form_writing"
    assert (usage[0]["input_tokens"], usage[0]["output_tokens"]) == (INPUT_TOKENS, OUTPUT_TOKENS)
    assert usage[0]["cost_usd"] > 0


@pytest.mark.asyncio
async def test_generator_routes_short_form_types_to_the_blurb_chain(fake_provider, usage, tenant_ctx):
    from app.modules.ai_writing import generator
    from app.modules.ai_writing.schemas import GenerateRequest

    request = GenerateRequest(
        generation_type="blurb", project_id=uuid.uuid4(), instructions=f"x {uuid.uuid4()}", stream=False
    )
    with tenant_ctx(uuid.uuid4()):
        response = await generator.generate_sync(request)
    assert response.content == FAKE_TEXT
    assert usage[0]["task_type"] == "blurb_ad_copy"


@pytest.mark.asyncio
async def test_generate_endpoint_streams_over_http_and_records_cost_for_the_callers_org(
    client, org_a, fake_provider, usage
):
    resp = await client.post(
        "/api/v1/generate",
        json={
            "generation_type": "chapter",
            "project_id": str(uuid.uuid4()),
            "instructions": f"Open on the lighthouse {uuid.uuid4()}",
            "stream": True,
        },
        headers=org_a.headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/event-stream")
    token_lines = [line for line in resp.text.splitlines() if line == "event: token"]
    assert len(token_lines) == len(STREAM_DELTAS)
    # The org context set by get_current_user is still there while the
    # StreamingResponse body runs, so the stream is billed to the caller.
    assert [u["org_id"] for u in usage] == [str(org_a.org_id)]


@pytest.mark.asyncio
async def test_writing_action_endpoint_records_cost_for_the_callers_org(client, org_a, fake_provider, usage):
    created = await client.post("/api/v1/books", json={"title": "P21 Book"}, headers=org_a.headers)
    assert created.status_code in (200, 201), created.text
    resp = await client.post(
        "/api/v1/writing/generate",
        json={"manuscript_id": created.json()["id"], "action": "write", "instruction": f"go {uuid.uuid4()}"},
        headers=org_a.headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["content"] == FAKE_TEXT
    assert resp.json()["model_used"] == fake_provider.requests[-1].model_id
    assert [u["org_id"] for u in usage] == [str(org_a.org_id)]


@pytest.mark.asyncio
async def test_generator_reports_an_empty_reply_as_a_provider_error_not_content(fake_provider, no_redis):
    from app.modules.ai_writing import generator

    fake_provider.content = ""
    with pytest.raises(generator.LLMProviderError) as info:
        await generator._call_llm([{"role": "user", "content": f"hi {uuid.uuid4()}"}], "auto")
    assert info.value.status_code == 502


# ---------------------------------------------------------------------------
# No direct SDK or provider construction left in the migrated files
# ---------------------------------------------------------------------------

# The three files that built their own client/provider/service before P-21.
# (The 503-without-key path of the generator is still covered by
# tests/unit/test_fx05_generator.py and test_fx05_writing_studio.py.)
MIGRATED_FILES = [
    MODULES / "ai_writing" / "generator.py",
    MODULES / "style_cloning" / "router.py",
    MODULES / "chrome_extension" / "service.py",
]
FORBIDDEN_MODULES = {"anthropic", "openai"}
FORBIDDEN_CALLS = {"AnthropicProvider", "OpenAIProvider", "LLMOrchestrationService", "AsyncAnthropic", "AsyncOpenAI"}


@pytest.mark.parametrize("path", MIGRATED_FILES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_no_direct_sdk_or_provider_construction(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = {alias.name.split(".")[0] for alias in node.names}
            assert not names & FORBIDDEN_MODULES, f"{path.name}:{node.lineno} imports an LLM SDK"
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            assert root not in FORBIDDEN_MODULES, f"{path.name}:{node.lineno} imports from an LLM SDK"
            assert not node.module or not node.module.startswith(
                "app.modules.llm_orchestration.providers."
            ), f"{path.name}:{node.lineno} imports a provider class directly"
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            assert name not in FORBIDDEN_CALLS, f"{path.name}:{node.lineno} constructs {name}() itself"
