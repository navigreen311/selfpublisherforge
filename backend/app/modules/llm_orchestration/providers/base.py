"""
Abstract LLM Provider Interface

Defines the contract that all provider implementations (Anthropic, OpenAI, etc.)
must satisfy, enabling a clean provider-abstraction layer.
"""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime


@dataclass
class LLMRequest:
    """Normalized request sent to any LLM provider."""

    prompt: str
    system_prompt: str | None = None
    model_id: str = ""
    max_tokens: int = 4096
    temperature: float = 0.7
    top_p: float = 1.0
    stop_sequences: list[str] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


@dataclass
class LLMResponse:
    """Normalized response from any LLM provider."""

    request_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    model_id: str = ""
    content: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    latency_ms: float = 0.0
    finish_reason: str = ""
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    metadata: dict = field(default_factory=dict)

    @property
    def succeeded(self) -> bool:
        return bool(self.content) and self.finish_reason != "error"


@dataclass
class ImageRequest:
    """Normalized image-generation request (one image per call)."""

    prompt: str
    # Empty = the provider's default image model.
    model_id: str = ""
    # "<width>x<height>" in pixels, one of the sizes the provider accepts.
    size: str = "1024x1024"
    quality: str = "standard"


@dataclass
class ImageResponse:
    """A generated image: where to fetch it, never placeholder bytes."""

    model_id: str
    url: str
    size: str
    quality: str
    # The prompt the provider actually used (DALL-E 3 rewrites prompts).
    revised_prompt: str = ""
    latency_ms: float = 0.0
    # Filled in by the factory from its image price table.
    cost_usd: float = 0.0


class ImageGenerationUnsupportedError(Exception):
    """The provider has no image-generation capability."""

    def __init__(self, provider_name: str) -> None:
        super().__init__(f"The {provider_name} provider does not support image generation.")
        self.provider_name = provider_name


class ImageGenerationError(Exception):
    """The provider supports images but this generation failed.

    ``kind`` is provider-neutral so callers can react without importing an
    SDK: ``"auth"`` (bad key), ``"rate_limit"``, ``"rejected"`` (the prompt
    was refused) or ``"api"`` (any other provider error).
    """

    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(detail)
        self.kind = kind
        self.detail = detail


@dataclass
class LLMStreamChunk:
    """A single chunk of streamed output."""

    delta: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    finish_reason: str | None = None
    model_id: str = ""


class BaseLLMProvider(ABC):
    """Abstract base class for LLM providers."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Return canonical provider name (e.g. 'anthropic', 'openai')."""
        ...

    @abstractmethod
    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Send a completion request and return the full response."""
        ...

    @abstractmethod
    async def generate_stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamChunk]:
        """Send a completion request and yield streamed chunks."""
        ...

    @abstractmethod
    async def health_check(self) -> bool:
        """Return True if the provider API is reachable."""
        ...

    async def generate_image(self, request: ImageRequest) -> ImageResponse:
        """Generate one image for *request*.

        Text-only providers keep this default and raise
        :class:`ImageGenerationUnsupportedError`; a provider that implements
        it raises :class:`ImageGenerationError` on failure and never returns
        an empty URL.
        """
        raise ImageGenerationUnsupportedError(self.provider_name)
