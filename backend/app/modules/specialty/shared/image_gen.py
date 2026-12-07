"""Image generation for specialty books, through the cover-design DALL-E generator.

Specialty books do not have their own image provider: they reuse
``cover_design.generator.generate_cover_image`` (OpenAI DALL-E 3), which is
the one real image path in the codebase. This module only adapts it:

* ``settings.IMAGE_PROVIDER`` must be ``"openai"`` and an OpenAI key must be
  configured, otherwise ``SpecialtyImageNotConfiguredError`` (503) -- callers
  save nothing.
* A generator error becomes ``SpecialtyImageGenerationFailedError`` (503).
* DALL-E returns a short-lived URL; the image bytes are downloaded here so
  the caller can store them through ``asset_store`` and keep a durable URL.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.config import get_settings
from app.core.exceptions import AppException

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.specialty.shared.asset_store import StoredAsset

logger = logging.getLogger(__name__)

MAX_GENERATED_IMAGE_BYTES = 25 * 1024 * 1024
IMAGE_MODEL = "dall-e-3"

# Width/height that steer the generator to one of DALL-E 3's sizes.
_ORIENTATION_DIMENSIONS = {
    "square": (1024, 1024),
    "portrait": (1024, 1792),
    "landscape": (1792, 1024),
}


class SpecialtyImageNotConfiguredError(AppException):
    """No image provider is configured (503)."""

    def __init__(self) -> None:
        super().__init__(
            status_code=503,
            code="IMAGE_GENERATION_NOT_CONFIGURED",
            message=(
                "AI illustration generation is not configured: set OPENAI_API_KEY "
                "(IMAGE_PROVIDER=openai) to enable it, or upload an illustration instead. Nothing was saved."
            ),
        )


class SpecialtyImageGenerationFailedError(AppException):
    """The provider is configured but generation failed (503)."""

    def __init__(self, reason: str) -> None:
        super().__init__(
            status_code=503,
            code="IMAGE_GENERATION_FAILED",
            message=f"AI illustration generation failed: {reason} Nothing was saved.",
        )


@dataclass(frozen=True)
class GeneratedImage:
    data: bytes
    content_type: str
    prompt_used: str
    model: str
    prompt_hash: str


def prompt_hash(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _provider_enabled() -> bool:
    return (get_settings().IMAGE_PROVIDER or "").strip().lower() == "openai"


async def _download(url: str) -> tuple[bytes, str]:
    """Fetch the generated image from the provider's (temporary) URL."""
    from app.core.safe_fetch import safe_get

    response = await safe_get(url, timeout=30.0, max_bytes=MAX_GENERATED_IMAGE_BYTES)
    if response.status_code != 200 or not response.content:
        raise SpecialtyImageGenerationFailedError(f"the image could not be downloaded (HTTP {response.status_code}).")
    content_type = response.headers.get("content-type", "image/png").split(";")[0].strip() or "image/png"
    return response.content, content_type


async def generate_image(prompt: str, *, orientation: str = "square") -> GeneratedImage:
    """Generate one image for *prompt* and return its bytes.

    Raises ``SpecialtyImageNotConfiguredError`` or
    ``SpecialtyImageGenerationFailedError``; never returns empty data.
    """
    if not _provider_enabled():
        raise SpecialtyImageNotConfiguredError()

    from app.modules.cover_design import generator
    from app.modules.cover_design.schemas import CoverDimensions

    width, height = _ORIENTATION_DIMENSIONS.get(orientation, _ORIENTATION_DIMENSIONS["square"])
    result = await generator.generate_cover_image(prompt, dimensions=CoverDimensions(width_px=width, height_px=height))

    if result.get("status") != "success" or not result.get("image_url"):
        error = str(result.get("error") or "unknown error")
        if "not configured" in error.lower():
            raise SpecialtyImageNotConfiguredError()
        logger.warning("Specialty image generation failed: %s", error)
        raise SpecialtyImageGenerationFailedError(error.rstrip(".") + ".")

    data, content_type = await _download(str(result["image_url"]))
    used = str(result.get("prompt_used") or prompt)
    return GeneratedImage(
        data=data, content_type=content_type, prompt_used=used, model=IMAGE_MODEL, prompt_hash=prompt_hash(prompt)
    )


async def generate_and_store(
    db: AsyncSession,
    org_id: UUID,
    path: str,
    prompt: str,
    *,
    orientation: str = "square",
    metadata: dict[str, Any] | None = None,
) -> tuple[StoredAsset, GeneratedImage]:
    """Generate an image and keep it in storage under the org's *path* (no extension)."""
    from app.modules.specialty.shared import asset_store

    image = await generate_image(prompt, orientation=orientation)
    stored = await asset_store.store_bytes(
        db,
        org_id,
        f"{path}.{asset_store.extension_for(image.content_type)}",
        image.data,
        content_type=image.content_type,
        metadata={"model": image.model, "prompt_hash": image.prompt_hash, **(metadata or {})},
    )
    return stored, image
