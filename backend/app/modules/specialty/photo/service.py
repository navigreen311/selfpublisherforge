"""Photo Integration service layer."""

from __future__ import annotations

import logging
import uuid as _uuid
from typing import Any
from uuid import UUID

from fastapi import UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundError
from app.modules.specialty.models.enums import PhotoUsageType
from app.modules.specialty.models.photo import PhotoReference
from app.modules.specialty.shared import asset_store, image_gen

logger = logging.getLogger(__name__)


async def list_photos(
    db: AsyncSession,
    org_id: UUID,
    *,
    page: int = 1,
    page_size: int = 20,
    book_type: str | None = None,
    book_id: UUID | None = None,
    usage_type: PhotoUsageType | None = None,
    search: str | None = None,
) -> dict[str, Any]:
    """List photo references with pagination and filters."""
    query = select(PhotoReference).where(
        PhotoReference.org_id == org_id,
        PhotoReference.is_active.is_(True),
    )

    if book_type:
        query = query.where(PhotoReference.book_type == book_type)
    if book_id:
        query = query.where(PhotoReference.book_id == book_id)
    if usage_type:
        query = query.where(PhotoReference.usage_type == usage_type.value)
    if search:
        query = query.where(PhotoReference.name.ilike(f"%{search}%"))

    # Count
    count_query = select(func.count()).select_from(query.subquery())
    total = (await db.execute(count_query)).scalar() or 0

    # Paginate
    offset = (page - 1) * page_size
    query = query.order_by(PhotoReference.created_at.desc()).offset(offset).limit(page_size)
    result = await db.execute(query)
    photos = result.scalars().all()

    return {
        "items": [_photo_to_dict(p) for p in photos],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


async def upload_photo(
    db: AsyncSession,
    org_id: UUID,
    file: UploadFile,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Store a photo reference (and a thumbnail) through the storage layer.

    The bytes must be a real PNG/JPEG/WEBP/GIF image; width and height are
    read from it. 503 (nothing saved) when storage is not configured.
    """
    file_content = await file.read()
    content_type, width, height = asset_store.validate_image(file_content)
    filename = (file.filename or "photo").replace("\\", "/").rsplit("/", 1)[-1] or "photo"
    ext = asset_store.extension_for(content_type)

    usage = payload.get("usage_type", "style_reference")
    book_id_raw = payload.get("book_id")
    try:
        book_id = _uuid.UUID(str(book_id_raw)) if book_id_raw else None
    except ValueError:
        raise AppException(status_code=422, code="INVALID_BOOK_ID", message="book_id is not a valid UUID.") from None

    photo_id = _uuid.uuid4()
    original = await asset_store.store_bytes(
        db,
        org_id,
        f"photos/{photo_id}/original.{ext}",
        file_content,
        content_type=content_type,
        file_name=filename,
        metadata={"photo_id": str(photo_id)},
    )
    thumbnail = await asset_store.store_bytes(
        db,
        org_id,
        f"photos/{photo_id}/thumbnail.png",
        _thumbnail(file_content),
        content_type="image/png",
        file_name=f"thumb_{filename.rsplit('.', 1)[0]}.png",
        metadata={"photo_id": str(photo_id), "thumbnail": True},
    )

    photo = PhotoReference(
        id=photo_id,
        org_id=org_id,
        name=payload.get("name") or filename,
        description=payload.get("description"),
        file_url=original.url,
        thumbnail_url=thumbnail.url,
        file_size_bytes=len(file_content),
        mime_type=content_type,
        width=width,
        height=height,
        usage_type=usage,
        book_type=payload.get("book_type"),
        book_id=book_id,
        is_active=True,
    )
    db.add(photo)
    await db.commit()
    await db.refresh(photo)
    return _photo_to_dict(photo)


THUMBNAIL_SIZE = (256, 256)


def _thumbnail(data: bytes) -> bytes:
    import io

    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        img.thumbnail(THUMBNAIL_SIZE)
        converted = img.convert("RGBA" if "A" in img.getbands() else "RGB")
        buf = io.BytesIO()
        converted.save(buf, format="PNG")
    return buf.getvalue()


async def get_photo(db: AsyncSession, org_id: UUID, photo_id: UUID) -> dict[str, Any]:
    """Get photo reference detail."""
    photo = await _get_or_404(db, org_id, photo_id)
    return _photo_to_dict(photo)


async def update_photo(db: AsyncSession, org_id: UUID, photo_id: UUID, payload: dict[str, Any]) -> dict[str, Any]:
    """Update photo reference metadata."""
    photo = await _get_or_404(db, org_id, photo_id)

    updatable = {"name", "description", "usage_type", "tags", "metadata_json", "book_type", "book_id"}
    for key, value in payload.items():
        if key in updatable:
            setattr(photo, key, value)

    await db.commit()
    await db.refresh(photo)
    return _photo_to_dict(photo)


async def delete_photo(db: AsyncSession, org_id: UUID, photo_id: UUID) -> bool:
    """Delete a photo reference (soft-delete)."""
    query = select(PhotoReference).where(
        PhotoReference.id == photo_id,
        PhotoReference.org_id == org_id,
        PhotoReference.is_active.is_(True),
    )
    result = await db.execute(query)
    photo = result.scalar_one_or_none()
    if not photo:
        return False

    photo.is_active = False
    await db.commit()
    return True


async def generate_with_references(
    db: AsyncSession,
    org_id: UUID,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Generate an image guided by the org's photo references.

    payload: {"reference_ids": [...], "prompt": "...", "usage_types": [...]}

    The image provider (DALL-E 3 via cover_design) takes text only, so the
    references guide the result through their names, descriptions, tags and
    usage -- the photos themselves are not sent. The response says so
    (``references_used_as``). 503 (nothing saved) without an image provider
    or storage.
    """
    reference_ids = payload.get("reference_ids", [])
    prompt = str(payload.get("prompt") or "").strip()
    usage_types = payload.get("usage_types", [])
    if not prompt:
        raise AppException(status_code=422, code="NO_PROMPT", message="A prompt is required.")

    references: list[PhotoReference] = []
    for ref_id in reference_ids:
        try:
            uid = ref_id if isinstance(ref_id, UUID) else _uuid.UUID(str(ref_id))
        except ValueError:
            continue
        query = select(PhotoReference).where(
            PhotoReference.id == uid,
            PhotoReference.org_id == org_id,
            PhotoReference.is_active.is_(True),
        )
        photo = (await db.execute(query)).scalar_one_or_none()
        if photo:
            references.append(photo)

    if not references:
        raise AppException(
            status_code=400,
            code="NO_PHOTO_REFERENCES",
            message="No valid photo references found for the given IDs.",
        )

    guidance = []
    for ref in references:
        bits = [ref.name or "reference"]
        if ref.description:
            bits.append(ref.description)
        if ref.tags:
            bits.append("tags: " + ", ".join(str(t) for t in ref.tags[:10]))
        usage = getattr(ref.usage_type, "value", ref.usage_type)
        guidance.append(f"{usage}: " + "; ".join(bits))
    full_prompt = f"{prompt}. Follow these reference notes -- " + " | ".join(guidance)

    generated_id = _uuid.uuid4()
    stored, image = await image_gen.generate_and_store(
        db,
        org_id,
        f"photos/generated/{generated_id}",
        full_prompt[:3800],
        metadata={"reference_ids": [str(r.id) for r in references]},
    )
    return {
        "generated_id": str(generated_id),
        "generated_url": stored.url,
        "asset_id": str(stored.asset_id),
        "prompt": prompt,
        "prompt_used": full_prompt[:3800],
        "usage_types": usage_types,
        "reference_count": len(references),
        "references": [_photo_to_dict(r) for r in references],
        "references_used_as": "text_description",
        "model": image.model,
        "status": "completed",
    }


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


async def _get_or_404(db: AsyncSession, org_id: UUID, photo_id: UUID) -> PhotoReference:
    query = select(PhotoReference).where(
        PhotoReference.id == photo_id,
        PhotoReference.org_id == org_id,
        PhotoReference.is_active.is_(True),
    )
    result = await db.execute(query)
    photo = result.scalar_one_or_none()
    if not photo:
        raise NotFoundError("PhotoReference", str(photo_id))
    return photo


def _photo_to_dict(photo: PhotoReference) -> dict[str, Any]:
    return {
        "id": str(photo.id),
        "name": photo.name,
        "description": photo.description,
        "file_url": photo.file_url,
        "thumbnail_url": photo.thumbnail_url,
        "file_size_bytes": photo.file_size_bytes,
        "mime_type": photo.mime_type,
        "width": photo.width,
        "height": photo.height,
        "usage_type": getattr(photo.usage_type, "value", photo.usage_type),
        "tags": photo.tags,
        "metadata_json": photo.metadata_json,
        "book_type": photo.book_type,
        "book_id": str(photo.book_id) if photo.book_id else None,
        "is_active": photo.is_active,
        "created_at": photo.created_at.isoformat() if photo.created_at else None,
        "updated_at": photo.updated_at.isoformat() if photo.updated_at else None,
    }
