"""P-18: marketing AI paths go through the llm_orchestration factory.

On main, launch_planner.py and social_generator.py built ``anthropic.AsyncAnthropic``
themselves (no cost recorded for the org, no provider routing) and fell back to
canned template text on any failure, so the Celery task saved a template plan
labelled ``"generator": "ai"``. Now: the factory with the org id, 503 without a
key or with an unusable answer, real provider content otherwise. Fake
providers only; no network.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models.marketing import SocialPlatform
from app.modules.llm_orchestration import factory
from app.modules.llm_orchestration.providers.base import (
    BaseLLMProvider,
    LLMRequest,
    LLMResponse,
    LLMStreamChunk,
)
from app.modules.llm_orchestration.router_config import ProviderName
from app.modules.llm_orchestration.service import LLMOrchestrationService
from app.modules.marketing import launch_planner, social_generator
from app.modules.marketing.launch_planner import LaunchPlanner
from app.modules.marketing.schemas import GenerateLaunchPlanRequest, GenerateSocialContentRequest
from app.modules.marketing.social_generator import SocialContentGenerator

ORG = uuid.uuid4()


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
def fake_llm(monkeypatch):
    """Route a fake key to a FakeAnthropic, and record the org of every completion."""
    seen_orgs: list[str | None] = []
    original = LLMOrchestrationService.complete

    async def recording_complete(self, request):
        seen_orgs.append(request.org_id)
        return await original(self, request)

    monkeypatch.setattr(LLMOrchestrationService, "complete", recording_complete)

    def install(content: str) -> tuple[FakeAnthropic, list[str | None]]:
        provider = FakeAnthropic(content)
        monkeypatch.setattr(
            factory, "get_settings", lambda: SimpleNamespace(ANTHROPIC_API_KEY="sk-ant-fake", OPENAI_API_KEY="")
        )
        monkeypatch.setitem(factory.DEFAULT_PROVIDER_FACTORIES, ProviderName.ANTHROPIC, lambda _k: provider)
        return provider, seen_orgs

    return install


@pytest.fixture
def no_llm(monkeypatch):
    monkeypatch.setattr(
        factory,
        "get_settings",
        lambda: SimpleNamespace(ANTHROPIC_API_KEY="YOUR_ANTHROPIC_API_KEY_HERE", OPENAI_API_KEY=""),
    )


# A unique title per call: the orchestration service caches completions by prompt.
def _plan_request() -> GenerateLaunchPlanRequest:
    return GenerateLaunchPlanRequest(
        book_id=uuid.uuid4(),
        book_title=f"Quiet Gardens {uuid.uuid4().hex[:8]}",
        genre="Self-Help",
        target_audience="Busy parents",
        launch_date=datetime(2027, 3, 1, tzinfo=UTC),
    )


def _social_request() -> GenerateSocialContentRequest:
    return GenerateSocialContentRequest(
        book_title=f"Quiet Gardens {uuid.uuid4().hex[:8]}",
        genre="Self-Help",
        target_audience="Busy parents",
        book_description="Small gardens for small evenings.",
        platforms=[SocialPlatform.TWITTER],
        tone="warm",
        num_posts_per_platform=1,
    )


def test_no_module_builds_an_anthropic_client():
    for mod in (launch_planner, social_generator):
        source = Path(mod.__file__).read_text(encoding="utf-8")
        assert "AsyncAnthropic" not in source and "import anthropic" not in source


@pytest.mark.asyncio
async def test_launch_plan_comes_from_the_provider_with_the_org(fake_llm):
    answer = {
        "phases": [
            {
                "phase_type": "pre_launch",
                "name": "Seed the list",
                "description": "Before launch",
                "tasks": [{"title": "Email 20 garden bloggers", "description": "Personal notes", "offset_days": -21}],
            }
        ]
    }
    provider, orgs = fake_llm("```json\n" + json.dumps(answer) + "\n```")
    plan = await LaunchPlanner().generate_plan_with_ai(_plan_request(), org_id=ORG)
    assert [p.name for p in plan.phases] == ["Seed the list"]
    assert plan.phases[0].tasks[0].title == "Email 20 garden bloggers"
    assert "Quiet Gardens" in provider.requests[0].prompt
    assert orgs == [str(ORG)]


@pytest.mark.asyncio
async def test_launch_plan_without_key_is_503_not_template(no_llm):
    with pytest.raises(factory.LLMProviderNotConfiguredError) as exc:
        await LaunchPlanner().generate_plan_with_ai(_plan_request(), org_id=ORG)
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_unusable_answer_is_503_not_template(fake_llm):
    fake_llm("Sure! Here is a great plan for you.")
    with pytest.raises(factory.LLMGenerationFailedError):
        await LaunchPlanner().generate_plan_with_ai(_plan_request(), org_id=ORG)
    fake_llm(json.dumps({"phases": []}))
    with pytest.raises(factory.LLMGenerationFailedError):
        await LaunchPlanner().generate_plan_with_ai(_plan_request(), org_id=ORG)


@pytest.mark.asyncio
async def test_social_posts_come_from_the_provider_with_the_org(fake_llm):
    answer = {
        "posts": [
            {"platform": "twitter", "content": "Ten minutes, one pot, one calm evening.", "hashtags": ["#garden"]}
        ]
    }
    _, orgs = fake_llm(json.dumps(answer))
    posts = await SocialContentGenerator().generate_content_with_ai(_social_request(), org_id=ORG)
    assert [p.content for p in posts] == ["Ten minutes, one pot, one calm evening."]
    assert orgs == [str(ORG)]


@pytest.mark.asyncio
async def test_social_without_key_or_posts_is_503(no_llm, fake_llm):
    with pytest.raises(factory.LLMProviderNotConfiguredError):
        await SocialContentGenerator().generate_content_with_ai(_social_request(), org_id=ORG)
    fake_llm(json.dumps({"posts": []}))
    with pytest.raises(factory.LLMGenerationFailedError):
        await SocialContentGenerator().generate_content_with_ai(_social_request(), org_id=ORG)
