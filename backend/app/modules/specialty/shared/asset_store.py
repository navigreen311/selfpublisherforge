"""Specialty-book asset storage on the platform storage layer.

Every image a specialty book produces or receives (generated illustrations,
uploads, cleaned line art, traced SVGs, photo references) is written to the
S3 bucket the storage module uses and recorded as a ``ContentAsset`` row, so
it is tenant-scoped (``ContentAsset`` is a ``TenantModel``) and can be read
back. Nothing here pretends to store: with no storage configured the call
fails with a 503 instead of returning a URL that points nowhere.

Keys are deterministic per org and logical path
(``orgs/<org>/specialty/<path>``), so re-generating a page's art replaces the
object and reuses its asset row instead of piling up orphans.

The URL stored on book/page rows is the stable API path
``/api/v1/specialty/assets/<asset_id>/content`` (served by the specialty
shared router, which checks the caller's org); a presigned S3 URL would
expire within the hour.
"""

from __future__ import annotations

import asyncio
import io
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.exceptions import AppException
from app.models.content import ContentAsset
from app.modules.storage.schemas import AssetStatus
from app.modules.storage.schemas import AssetType as StorageAssetType

logger = logging.getLogger(__name__)

ASSET_URL_TEMPLATE = "/api/v1/specialty/assets/{asset_id}/content"

MAX_IMAGE_UPLOAD_BYTES = 20 * 1024 * 1024
ALLOWED_IMAGE_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}

_PLACEHOLDER_PREFIX = "YOUR_"

# Tests (and any caller with its own client) may set this to an object with
# ``put_object`` / ``get_object``; when it is None the storage module's boto3
# client is used, which requires real AWS credentials.
_client_override: Any = None


class StorageNotConfiguredError(AppException):
    """No object storage is configured, so the asset cannot be kept (503)."""

    def __init__(self) -> None:
        super().__init__(
            status_code=503,
            code="STORAGE_NOT_CONFIGURED",
            message=(
                "File storage is not configured: set AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY "
                "and S3_BUCKET. Nothing was saved."
            ),
        )


class StorageUnavailableError(AppException):
    """Storage is configured but the write/read failed (503)."""

    def __init__(self, operation: str) -> None:
        super().__init__(
            status_code=503,
            code="STORAGE_UNAVAILABLE",
            message=f"File storage {operation} failed. Nothing was saved; try again later.",
        )


@dataclass(frozen=True)
class StoredAsset:
    asset_id: uuid.UUID
    url: str
    s3_key: str
    size: int
    content_type: str


def asset_url(asset_id: uuid.UUID) -> str:
    return ASSET_URL_TEMPLATE.format(asset_id=asset_id)


def _storage_configured() -> bool:
    s = get_settings()
    keys = (s.AWS_ACCESS_KEY_ID, s.AWS_SECRET_ACCESS_KEY)
    return all(k and not str(k).startswith(_PLACEHOLDER_PREFIX) for k in keys) and bool(s.S3_BUCKET)


def _client() -> Any:
    if _client_override is not None:
        return _client_override
    if not _storage_configured():
        raise StorageNotConfiguredError()
    import boto3
    from botocore.config import Config as BotoConfig

    s = get_settings()
    return boto3.client(
        "s3",
        region_name=s.S3_REGION,
        aws_access_key_id=s.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=s.AWS_SECRET_ACCESS_KEY,
        config=BotoConfig(signature_version="s3v4"),
    )


def _bucket() -> str:
    return get_settings().S3_BUCKET


def build_key(org_id: uuid.UUID, path: str) -> str:
    """Return the S3 key for *path* inside the org's specialty prefix."""
    clean = "/".join(part for part in path.replace("\\", "/").split("/") if part not in ("", ".", ".."))
    return f"orgs/{org_id}/specialty/{clean}"


async def store_bytes(
    db: AsyncSession,
    org_id: uuid.UUID,
    path: str,
    data: bytes,
    *,
    content_type: str,
    file_name: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> StoredAsset:
    """Write *data* to storage under the org's *path* and record it.

    Re-storing the same path overwrites the object and updates the existing
    asset row. Raises ``StorageNotConfiguredError`` / ``StorageUnavailableError``
    (both 503) rather than returning a URL for bytes that were not kept.
    """
    if not data:
        raise AppException(status_code=422, code="EMPTY_ASSET", message="Refusing to store an empty file.")

    s3_key = build_key(org_id, path)
    client = _client()
    try:
        await asyncio.to_thread(client.put_object, Bucket=_bucket(), Key=s3_key, Body=data, ContentType=content_type)
    except (BotoCoreError, ClientError) as exc:
        logger.warning("Specialty asset write failed for key %s: %s", s3_key, type(exc).__name__)
        raise StorageUnavailableError("write") from exc

    existing = (
        await db.execute(
            select(ContentAsset).where(
                ContentAsset.org_id == org_id,
                ContentAsset.s3_key == s3_key,
                ContentAsset.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()

    name = file_name or s3_key.rsplit("/", 1)[-1]
    asset = existing or ContentAsset(id=uuid.uuid4(), org_id=org_id, s3_key=s3_key)
    asset.asset_type = StorageAssetType.IMAGE.value
    asset.file_name = name[:255]
    asset.content_type = content_type
    asset.mime_type = content_type
    asset.size = len(data)
    asset.file_size = len(data)
    asset.status = AssetStatus.READY.value
    asset.metadata_ = {"source": "specialty", "path": path, **(metadata or {})}
    asset.file_url = asset_url(asset.id)
    if existing is None:
        db.add(asset)
    await db.flush()

    return StoredAsset(
        asset_id=asset.id, url=asset_url(asset.id), s3_key=s3_key, size=len(data), content_type=content_type
    )


async def _read_key(s3_key: str) -> bytes | None:
    client = _client()
    try:
        response = await asyncio.to_thread(client.get_object, Bucket=_bucket(), Key=s3_key)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("NoSuchKey", "404", "NotFound"):
            return None
        raise StorageUnavailableError("read") from exc
    except BotoCoreError as exc:
        raise StorageUnavailableError("read") from exc
    body = response["Body"]
    return bytes(await asyncio.to_thread(body.read))


async def fetch_bytes(db: AsyncSession, org_id: uuid.UUID, path: str) -> bytes | None:
    """Return the bytes stored at the org's *path*, or None if nothing is there.

    The asset row is looked up first (org-filtered), so another org's object
    is never read even if its key were guessed.
    """
    s3_key = build_key(org_id, path)
    asset = (
        await db.execute(
            select(ContentAsset).where(
                ContentAsset.org_id == org_id,
                ContentAsset.s3_key == s3_key,
                ContentAsset.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if asset is None:
        return None
    return await _read_key(s3_key)


async def read_asset(db: AsyncSession, org_id: uuid.UUID, asset_id: uuid.UUID) -> tuple[bytes, str, str]:
    """Return ``(data, content_type, file_name)`` of one of the org's specialty assets (404 otherwise)."""
    asset = (
        await db.execute(
            select(ContentAsset).where(
                ContentAsset.id == asset_id,
                ContentAsset.org_id == org_id,
                ContentAsset.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    not_found = AppException(status_code=404, code="ASSET_NOT_FOUND", message="The requested asset does not exist.")
    if asset is None or not asset.s3_key or not (asset.metadata_ or {}).get("source") == "specialty":
        raise not_found
    data = await _read_key(asset.s3_key)
    if data is None:
        raise not_found
    return data, asset.content_type or "application/octet-stream", asset.file_name or "asset"


def validate_image(data: bytes) -> tuple[str, int, int]:
    """Check *data* really is an image of an allowed format.

    Returns ``(content_type, width, height)``; raises a 422 otherwise. The
    declared content type of an upload is not trusted -- the bytes decide.
    """
    if not data:
        raise AppException(status_code=422, code="EMPTY_UPLOAD", message="The uploaded file is empty.")
    if len(data) > MAX_IMAGE_UPLOAD_BYTES:
        raise AppException(
            status_code=413,
            code="UPLOAD_TOO_LARGE",
            message=f"Images may be at most {MAX_IMAGE_UPLOAD_BYTES // (1024 * 1024)} MB.",
        )
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt = (img.format or "").upper()
            width, height = img.size
            img.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise AppException(
            status_code=422, code="INVALID_IMAGE", message="The uploaded file is not a readable image."
        ) from exc
    if fmt not in ALLOWED_IMAGE_FORMATS:
        raise AppException(
            status_code=422,
            code="UNSUPPORTED_IMAGE_FORMAT",
            message=f"Unsupported image format {fmt or 'unknown'}; use PNG, JPEG, WEBP or GIF.",
        )
    return ALLOWED_IMAGE_FORMATS[fmt], width, height


def extension_for(content_type: str) -> str:
    return {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}.get(content_type, "bin")
