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
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from app.config import get_settings
from app.core.exceptions import AppException
from app.modules.llm_orchestration.providers.base import BaseLLMProvider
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
