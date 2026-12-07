"""Shared LLM provider factory.

The one place that turns configured API keys into registered LLM providers.

Before this module existed, every caller built a bare
``LLMOrchestrationService()``. That service starts with no providers, so the
orchestrator skipped every model in the chain and handed back an empty
string, which the specialty book services then stored and returned with a
200. Callers now go through :func:`get_llm_service` or :func:`generate_text`:

* a provider is registered only when its API key is set to a real value
  (not empty, not the ``YOUR_..._HERE`` placeholder from ``app.config``);
* when no provider can serve the request, :class:`LLMProviderNotConfiguredError`
  is raised (HTTP 503 through the global ``AppException`` handler);
* when providers are registered but produce no text, :class:`LLMGenerationFailedError`
  is raised (also 503), so empty content never reaches a response.

Images (Q-03) go through :func:`generate_image`: the first configured
provider that implements ``BaseLLMProvider.generate_image`` serves it (today
only OpenAI); no such provider means :class:`ImageProviderNotConfiguredError`
(503), never a placeholder image.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from app.config import get_settings
from app.core.exceptions import AppException
from app.modules.llm_orchestration.providers.base import (
    BaseLLMProvider,
    ImageGenerationUnsupportedError,
    ImageRequest,
    ImageResponse,
)
from app.modules.llm_orchestration.router_config import ProviderName
from app.modules.llm_orchestration.schemas import CompletionRequest, ModelConfig, TaskTypeEnum
from app.modules.llm_orchestration.service import LLMOrchestrationService

logger = logging.getLogger(__name__)

ProviderFactory = Callable[[str], BaseLLMProvider]

# Settings attribute holding each provider's API key.
PROVIDER_KEY_SETTINGS: dict[ProviderName, str] = {
    ProviderName.ANTHROPIC: "ANTHROPIC_API_KEY",
    ProviderName.OPENAI: "OPENAI_API_KEY",
}


# ---------------------------------------------------------------------------
# Errors (mapped to HTTP 503 by the global AppException handler)
# ---------------------------------------------------------------------------


class LLMProviderNotConfiguredError(AppException):
    """No LLM provider is configured that can serve the request (503)."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            status_code=503,
            code="LLM_PROVIDER_NOT_CONFIGURED",
            message=message
            or (
                "AI text generation is not configured. Set ANTHROPIC_API_KEY "
                "(or OPENAI_API_KEY) in the server environment."
            ),
        )


class LLMGenerationFailedError(AppException):
    """Providers are configured but returned no content (503)."""

    def __init__(self, reason: str | None = None) -> None:
        detail = f" ({reason})" if reason else ""
        super().__init__(
            status_code=503,
            code="LLM_GENERATION_FAILED",
            message=f"AI text generation failed and returned no content{detail}. Try again later.",
        )


class ImageGenerationNotConfiguredError(AppException):
    """Illustration generation has no image provider behind it (503)."""

    def __init__(self) -> None:
        super().__init__(
            status_code=503,
            code="IMAGE_GENERATION_NOT_CONFIGURED",
            message=(
                "AI illustration generation is not available: no image-generation "
                "provider is integrated for specialty books. Upload an illustration instead."
            ),
        )


class ImageProviderNotConfiguredError(AppException):
    """No configured provider can generate images (503)."""

    def __init__(self) -> None:
        super().__init__(
            status_code=503,
            code="IMAGE_GENERATION_NOT_CONFIGURED",
            message="AI image generation is not configured. Set OPENAI_API_KEY in the server environment.",
        )


# ---------------------------------------------------------------------------
# Provider construction
# ---------------------------------------------------------------------------


def is_configured_api_key(value: str | None) -> bool:
    """Return True if *value* looks like a real key (not empty, not a placeholder)."""
    if value is None:
        return False
    stripped = value.strip()
    if not stripped:
        return False
    return not (stripped.startswith("YOUR_") and stripped.endswith("_HERE"))


def _anthropic_factory(api_key: str) -> BaseLLMProvider:
    from app.modules.llm_orchestration.providers.anthropic import AnthropicProvider

    return AnthropicProvider(api_key=api_key)


def _openai_factory(api_key: str) -> BaseLLMProvider:
    from app.modules.llm_orchestration.providers.openai import OpenAIProvider

    return OpenAIProvider(api_key=api_key)


DEFAULT_PROVIDER_FACTORIES: dict[ProviderName, ProviderFactory] = {
    ProviderName.ANTHROPIC: _anthropic_factory,
    ProviderName.OPENAI: _openai_factory,
}


def build_default_providers(
    settings: Any | None = None,
    *,
    factories: Mapping[ProviderName, ProviderFactory] | None = None,
) -> dict[ProviderName, BaseLLMProvider]:
    """Build a provider for every provider whose API key is configured.

    *settings* defaults to :func:`app.config.get_settings`. *factories*
    replaces the provider constructors (tests pass fakes here so no SDK
    client and no network call is made).
    """
    cfg = settings if settings is not None else get_settings()
    builders = dict(DEFAULT_PROVIDER_FACTORIES)
    if factories:
        builders.update(factories)

    providers: dict[ProviderName, BaseLLMProvider] = {}
    for name, setting_name in PROVIDER_KEY_SETTINGS.items():
        api_key = getattr(cfg, setting_name, None)
        if not is_configured_api_key(api_key):
            continue
        builder = builders.get(name)
        if builder is None:
            continue
        providers[name] = builder(str(api_key))
    return providers


def get_llm_service(
    settings: Any | None = None,
    *,
    factories: Mapping[ProviderName, ProviderFactory] | None = None,
) -> LLMOrchestrationService:
    """Return an :class:`LLMOrchestrationService` with the configured providers.

    Raises :class:`LLMProviderNotConfiguredError` when no API key is set.
    """
    providers = build_default_providers(settings, factories=factories)
    if not providers:
        raise LLMProviderNotConfiguredError()
    return LLMOrchestrationService(providers=providers)


# ---------------------------------------------------------------------------
# One-call text generation
# ---------------------------------------------------------------------------


async def generate_text(
    prompt: str,
    *,
    system_prompt: str | None = None,
    task_type: TaskTypeEnum = TaskTypeEnum.LONG_FORM_WRITING,
    max_tokens: int | None = None,
    org_id: str | None = None,
    service: LLMOrchestrationService | None = None,
) -> str:
    """Generate text and return it, or raise; never return an empty string.

    Raises
    ------
    LLMProviderNotConfiguredError
        No provider is configured, or none of the configured providers
        serves a model in *task_type*'s routing chain.
    LLMGenerationFailedError
        Providers were tried but produced no content (API errors, budget
        exceeded, ...).
    """
    svc = service if service is not None else get_llm_service()

    if not svc.can_serve(task_type.value):
        configured = ", ".join(sorted(p.value for p in svc.registered_providers)) or "none"
        raise LLMProviderNotConfiguredError(
            f"AI text generation is not configured for '{task_type.value}': no configured "
            f"provider serves its models (configured: {configured}). Set ANTHROPIC_API_KEY "
            "in the server environment."
        )

    request = CompletionRequest(
        prompt=prompt,
        system_prompt=system_prompt or None,
        task_type=task_type,
        config=ModelConfig(max_tokens=max_tokens),
        org_id=org_id,
    )
    response = await svc.complete(request)

    if not response.content or not response.content.strip():
        reason = response.metadata.get("error") if response.metadata else None
        logger.error("LLM generation returned no content for task=%s reason=%s", task_type.value, reason)
        raise LLMGenerationFailedError(reason)

    return response.content


# ---------------------------------------------------------------------------
# One-call image generation (Q-03)
# ---------------------------------------------------------------------------

IMAGE_TASK_TYPE = "image_generation"

# USD per image, by (model, quality, size): OpenAI's published DALL-E 3 prices.
# CostTracker prices tokens only, so the image price is charged to the org's
# spend here (see generate_image).
IMAGE_PRICING_USD: dict[tuple[str, str, str], float] = {
    ("dall-e-3", "standard", "1024x1024"): 0.040,
    ("dall-e-3", "standard", "1024x1792"): 0.080,
    ("dall-e-3", "standard", "1792x1024"): 0.080,
    ("dall-e-3", "hd", "1024x1024"): 0.080,
    ("dall-e-3", "hd", "1024x1792"): 0.120,
    ("dall-e-3", "hd", "1792x1024"): 0.120,
}


def image_cost_usd(model_id: str, quality: str, size: str) -> float:
    """Price of one image, or 0.0 (with a warning) for an unpriced combination."""
    price = IMAGE_PRICING_USD.get((model_id, quality, size))
    if price is None:
        logger.warning("No image pricing for model=%s quality=%s size=%s, cost = 0", model_id, quality, size)
        return 0.0
    return price


async def generate_image(
    prompt: str,
    *,
    size: str = "1024x1024",
    quality: str = "standard",
    model_id: str = "",
    org_id: str | None = None,
    settings: Any | None = None,
    factories: Mapping[ProviderName, ProviderFactory] | None = None,
    cost_tracker: Any | None = None,
) -> ImageResponse:
    """Generate one image through the first configured provider that can.

    Checks the org's budget first and, on success, records the usage and the
    image's price for *org_id* through :class:`CostTracker`, as the text path
    does.

    Raises
    ------
    ImageProviderNotConfiguredError
        No configured provider implements image generation (503).
    LLMGenerationFailedError
        The org's budget refuses the image's price (503).
    ImageGenerationError
        The provider tried and failed (bad key, rate limit, refused prompt...).
    """
    from app.modules.llm_orchestration.cost_tracker import CostTracker

    providers = build_default_providers(settings, factories=factories)
    request = ImageRequest(prompt=prompt, model_id=model_id, size=size, quality=quality)
    tracker = cost_tracker if cost_tracker is not None else CostTracker()

    if org_id and not tracker.check_budget(org_id, image_cost_usd(model_id or "dall-e-3", quality, size)):
        logger.warning("Image generation refused: budget exceeded for org %s", org_id)
        raise LLMGenerationFailedError("monthly_budget_exceeded")

    for name, provider in providers.items():
        try:
            response = await provider.generate_image(request)
        except ImageGenerationUnsupportedError:
            continue

        response.cost_usd = image_cost_usd(response.model_id, response.quality, response.size)
        if org_id:
            await tracker.record_usage(
                org_id=org_id,
                model_id=response.model_id,
                task_type=IMAGE_TASK_TYPE,
                input_tokens=0,
                output_tokens=0,
            )
            if response.cost_usd:
                await tracker.record_spend(org_id, response.cost_usd)
        logger.info(
            "Image generated: provider=%s model=%s size=%s cost=$%.3f",
            name.value,
            response.model_id,
            response.size,
            response.cost_usd,
        )
        return response

    raise ImageProviderNotConfiguredError()
