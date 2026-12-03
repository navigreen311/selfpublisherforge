"""Export storage: where generated EPUB/PDF bytes live.

The platform's storage layer is S3 (``app/modules/storage`` uses the same
bucket and credentials). Exports are written under ``exports/`` with a
deterministic key and handed out through short-lived presigned GET URLs from
the authenticated, org-scoped ``GET /publishing/exports/{id}/download`` route.
The bucket itself stays private; a stored URL is never a public link.

Tests replace the backend with :func:`set_export_storage`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from typing import Any, Protocol, cast

from app.config import get_settings

logger = logging.getLogger(__name__)

# Presigned download links live this long. Short: the route mints a new one
# per request, so nothing needs to stay valid for long.
DOWNLOAD_URL_TTL_SECONDS = 900

CONTENT_TYPES = {"epub": "application/epub+zip", "pdf": "application/pdf"}


class ExportStorageError(RuntimeError):
    """The storage backend refused or failed a read/write."""


class ExportStorage(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> None: ...

    def download_url(self, key: str, filename: str, expires_in: int = DOWNLOAD_URL_TTL_SECONDS) -> str: ...


class S3ExportStorage:
    """Private S3 bucket from settings; downloads via presigned GET URLs."""

    def __init__(self, client: Any = None, bucket: str | None = None) -> None:
        settings = get_settings()
        if client is None:
            import boto3
            from botocore.config import Config as BotoConfig

            client = boto3.client(
                "s3",
                region_name=settings.S3_REGION,
                aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
                aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
                config=BotoConfig(signature_version="s3v4"),
            )
        self._s3 = client
        self._bucket = bucket or settings.S3_BUCKET

    def put(self, key: str, data: bytes, content_type: str) -> None:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            self._s3.put_object(Bucket=self._bucket, Key=key, Body=data, ContentType=content_type)
        except (BotoCoreError, ClientError) as exc:
            raise ExportStorageError(f"could not store export: {exc}") from exc
        logger.info("Stored export %d bytes at s3://%s/%s", len(data), self._bucket, key)

    def download_url(self, key: str, filename: str, expires_in: int = DOWNLOAD_URL_TTL_SECONDS) -> str:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            url = self._s3.generate_presigned_url(
                ClientMethod="get_object",
                Params={
                    "Bucket": self._bucket,
                    "Key": key,
                    "ResponseContentDisposition": f'attachment; filename="{filename}"',
                },
                ExpiresIn=expires_in,
            )
        except (BotoCoreError, ClientError) as exc:
            raise ExportStorageError(f"could not sign download link: {exc}") from exc
        return cast("str", url)


_storage: ExportStorage | None = None


def get_export_storage() -> ExportStorage:
    global _storage
    if _storage is None:
        _storage = S3ExportStorage()
    return _storage


def set_export_storage(storage: ExportStorage | None) -> None:
    """Replace the backend (tests); ``None`` restores the S3 default lazily."""
    global _storage
    _storage = storage


# ---------------------------------------------------------------------------
# Deterministic naming
# ---------------------------------------------------------------------------


def input_fingerprint(payload: dict[str, Any]) -> str:
    """SHA-256 over the canonical JSON of everything that shapes the output."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def export_storage_key(org_id: uuid.UUID | str, book_id: uuid.UUID | str, fmt: str, fingerprint: str) -> str:
    return f"exports/{org_id}/{book_id}/{fmt}/{fingerprint}.{fmt}"


def download_filename(title: str | None, fmt: str) -> str:
    safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in (title or "export")).strip() or "export"
    return f"{safe[:80].replace(' ', '_')}.{fmt}"
