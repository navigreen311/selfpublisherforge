"""Where export bundles live: the platform's S3 bucket, via the storage module's client.

Bundles are written under ``privacy-exports/<org_id>/<user_id>/<request_id>.zip``
and are never served by a presigned URL: the download route checks the owner
and the expiry on every request and streams the object itself, so a leaked
link is worth nothing.
"""

from __future__ import annotations

import uuid
from typing import Any, Protocol

from app.config import get_settings


class ExportStore(Protocol):
    def put(self, key: str, data: bytes) -> None: ...

    def get(self, key: str) -> bytes: ...

    def delete(self, key: str) -> None: ...


class S3ExportStore:
    """The production store (``S3_BUCKET``), using the storage module's client."""

    def __init__(self, client: Any = None, bucket: str | None = None) -> None:
        if client is None:
            from app.modules.storage.service import _get_s3_client

            client = _get_s3_client()
        self._s3: Any = client  # boto3 clients are untyped
        self._bucket = bucket or get_settings().S3_BUCKET

    def put(self, key: str, data: bytes) -> None:
        self._s3.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=data,
            ContentType="application/zip",
            ServerSideEncryption="AES256",
        )

    def get(self, key: str) -> bytes:
        obj = self._s3.get_object(Bucket=self._bucket, Key=key)
        return bytes(obj["Body"].read())

    def delete(self, key: str) -> None:
        self._s3.delete_object(Bucket=self._bucket, Key=key)


def get_export_store() -> ExportStore:
    """The store export and download use (tests replace this function)."""
    return S3ExportStore()


def export_key(org_id: uuid.UUID, user_id: uuid.UUID, request_id: uuid.UUID) -> str:
    return f"privacy-exports/{org_id}/{user_id}/{request_id}.zip"


__all__ = ["ExportStore", "S3ExportStore", "export_key", "get_export_store"]
