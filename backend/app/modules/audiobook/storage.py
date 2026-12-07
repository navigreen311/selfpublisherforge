"""Audiobook audio on the platform storage service.

Chapter audio (written by the generation worker) and finished exports are
stored through the platform's export storage (``publishing_ops.storage``,
added by P-03): a private S3 bucket written with ``put`` and handed out
through short-lived presigned GET links. The value kept on a row
(``AudiobookChapter.audio_url``, ``AudiobookExport.file_url``) is the storage
key, never a local path and never a public URL.

Keys are deterministic per org and object, so a retry or a redelivery that
stores again overwrites the same object instead of leaving orphans::

    audiobooks/<org>/<project>/chapters/<chapter>.<ext>
    audiobooks/<org>/<project>/exports/<export>.<ext>

Rows written before this module stored ``s3://<local path>``: a path on the
worker that produced it. Those are still read when the file is present on
this machine; otherwise :class:`LegacyAudioUnavailableError` says so plainly
(regenerate the chapter) rather than crashing on a path that is not there.

Tests replace the backend with ``publishing_ops.storage.set_export_storage``;
the double must offer ``get(key) -> bytes`` besides ``put``/``download_url``.
"""

from __future__ import annotations

import tempfile
import uuid
from pathlib import Path
from typing import Any, Protocol, cast

from app.modules.publishing_ops.storage import (
    ExportStorageError,
    S3ExportStorage,
    get_export_storage,
)

LEGACY_PREFIX = "s3://"
KEY_PREFIX = "audiobooks/"

# Presigned audiobook download links live this long (the route says one hour).
DOWNLOAD_URL_TTL_SECONDS = 3600

CONTENT_TYPES = {
    "mp3": "audio/mpeg",
    "m4b": "audio/mp4",
    "flac": "audio/flac",
    "wav": "audio/wav",
    "ogg": "audio/ogg",
}


class AudiobookStorage(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> None: ...

    def get(self, key: str) -> bytes: ...

    def download_url(self, key: str, filename: str, expires_in: int = DOWNLOAD_URL_TTL_SECONDS) -> str: ...


class LegacyAudioUnavailableError(RuntimeError):
    """A pre-storage ``s3://<local path>`` row whose file is not on this machine."""


class S3AudiobookStorage(S3ExportStorage):
    """The platform S3 export storage, plus reading an object back."""

    def get(self, key: str) -> bytes:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self._s3.get_object(Bucket=self._bucket, Key=key)
            return cast("bytes", response["Body"].read())
        except (BotoCoreError, ClientError) as exc:
            raise ExportStorageError(f"could not read stored audio: {exc}") from exc


def get_audiobook_storage() -> AudiobookStorage:
    """The platform storage backend, able to read as well as write."""
    platform: Any = get_export_storage()
    if isinstance(platform, S3AudiobookStorage):
        return platform
    if isinstance(platform, S3ExportStorage):
        # Same client and bucket as the platform storage.
        return S3AudiobookStorage(client=platform._s3, bucket=platform._bucket)
    if not callable(getattr(platform, "get", None)):
        raise ExportStorageError("the configured storage backend cannot read objects back")
    return cast("AudiobookStorage", platform)


def content_type_for(fmt: str) -> str:
    return CONTENT_TYPES.get(fmt.lower().lstrip("."), "application/octet-stream")


def chapter_audio_key(org_id: Any, project_id: Any, chapter_id: Any, ext: str) -> str:
    return f"{KEY_PREFIX}{org_id}/{project_id}/chapters/{chapter_id}.{ext.lower().lstrip('.')}"


def export_key(org_id: Any, project_id: Any, export_id: Any, fmt: str) -> str:
    return f"{KEY_PREFIX}{org_id}/{project_id}/exports/{export_id}.{fmt.lower().lstrip('.')}"


def is_legacy_location(value: str | None) -> bool:
    """True for a pre-storage ``s3://<local path>`` placeholder."""
    return bool(value) and str(value).startswith(LEGACY_PREFIX)


def is_storage_key(value: str | None) -> bool:
    return bool(value) and str(value).startswith(KEY_PREFIX)


def store_file(key: str, path: Path, content_type: str) -> int:
    """Upload the file at *path* under *key*; returns its size in bytes."""
    data = Path(path).read_bytes()
    if not data:
        raise ExportStorageError("refusing to store an empty audio file")
    get_audiobook_storage().put(key, data, content_type)
    return len(data)


def store_bytes(key: str, data: bytes, content_type: str) -> int:
    if not data:
        raise ExportStorageError("refusing to store an empty audio file")
    get_audiobook_storage().put(key, data, content_type)
    return len(data)


def legacy_local_path(value: str) -> Path:
    """The local path a pre-storage ``s3://<path>`` row points at."""
    return Path(value[len(LEGACY_PREFIX) :] if value.startswith(LEGACY_PREFIX) else value)


def fetch_to_local(value: str, *, temp_dir: Path | None = None) -> Path:
    """Return a local file holding the audio a row points at.

    * a storage key is read from storage into a temporary file;
    * a legacy ``s3://<local path>`` is used in place if the file exists,
      else :class:`LegacyAudioUnavailableError`;
    * any other value is treated as a local path (and must exist).
    """
    if is_storage_key(value):
        data = get_audiobook_storage().get(value)
        suffix = Path(value).suffix or ".bin"
        directory = temp_dir or Path(tempfile.gettempdir())
        directory.mkdir(parents=True, exist_ok=True)
        out = directory / f"ab_{uuid.uuid4().hex}{suffix}"
        out.write_bytes(data)
        return out

    path = legacy_local_path(value)
    if not path.is_file():
        if is_legacy_location(value):
            raise LegacyAudioUnavailableError(
                "This audio was recorded by an older version as a file on the worker that made it "
                f"({value}), and that file is not available here. Regenerate the chapter to store it."
            )
        raise FileNotFoundError(str(path))
    return path
