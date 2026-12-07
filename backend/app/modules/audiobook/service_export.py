"""Service layer for audiobook export & download operations."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta

from kombu.exceptions import OperationalError as BrokerOperationalError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.audiobook import storage as ab_storage
from app.modules.audiobook.models import (
    Audiobook,
    AudiobookExport,
    ExportFormat,
    ExportStatus,
    TargetPlatform,
)
from app.modules.publishing_ops.storage import ExportStorageError

logger = logging.getLogger(__name__)


async def _get_audiobook_for_org(
    db: AsyncSession,
    project_id: uuid.UUID,
    org_id: uuid.UUID,
) -> Audiobook | None:
    """Find the org's export-side Audiobook for the route's ``project_id``.

    The export routes are mounted under ``/audiobooks/projects/{project_id}``
    like the rest of the studio, so ``project_id`` is an AudiobookProject id;
    the Audiobook row for it shares that id. Rows keyed the old way (on the
    ``projects.id`` in ``Audiobook.project_id``) are still found.
    """
    stmt = select(Audiobook).where(
        Audiobook.id == project_id,
        Audiobook.org_id == org_id,
        Audiobook.deleted_at.is_(None),
    )
    audiobook = (await db.execute(stmt)).scalar_one_or_none()
    if audiobook is not None:
        return audiobook
    legacy = (
        select(Audiobook)
        .where(
            Audiobook.project_id == project_id,
            Audiobook.org_id == org_id,
            Audiobook.deleted_at.is_(None),
        )
        .order_by(Audiobook.created_at)
        .limit(1)
    )
    return (await db.execute(legacy)).scalar_one_or_none()


async def resolve_audiobook_for_export(
    db: AsyncSession,
    project_id: uuid.UUID,
    org_id: uuid.UUID,
) -> Audiobook | None:
    """The Audiobook to attach a new export to, creating it for a studio project.

    Returns None when ``project_id`` is neither an existing Audiobook of the
    org nor one of the org's AudiobookProjects (the route answers 404).
    """
    audiobook = await _get_audiobook_for_org(db, project_id, org_id)
    if audiobook is not None:
        return audiobook

    from app.models.audiobook import AudiobookProject
    from app.models.project import Book

    row = (
        await db.execute(
            select(AudiobookProject, Book.project_id)
            .join(Book, Book.id == AudiobookProject.book_id)
            .where(
                AudiobookProject.id == project_id,
                AudiobookProject.org_id == org_id,
                AudiobookProject.deleted_at.is_(None),
            )
        )
    ).first()
    if row is None:
        return None
    ab_project, book_project_id = row
    audiobook = Audiobook(
        id=ab_project.id,
        org_id=org_id,
        project_id=book_project_id,
        title=ab_project.title,
        settings={"audiobook_project_id": str(ab_project.id)},
    )
    db.add(audiobook)
    await db.flush()
    return audiobook


async def create_export(
    db: AsyncSession,
    audiobook_id: uuid.UUID,
    format_: str,
    platform: str,
) -> AudiobookExport:
    """Create a new export job (queued status)."""
    export = AudiobookExport(
        audiobook_id=audiobook_id,
        format=ExportFormat(format_),
        target_platform=TargetPlatform(platform),
        status=ExportStatus.QUEUED,
    )
    db.add(export)
    await db.flush()
    return export


# What "the broker is unreachable" looks like from ``.delay()`` (as in
# publishing_ops.service): kombu wraps transport failures in OperationalError.
BROKER_UNAVAILABLE_ERRORS: tuple[type[BaseException], ...] = (
    BrokerOperationalError,
    ConnectionError,
    TimeoutError,
    OSError,
)


class ExportQueueUnavailableError(AppException):
    def __init__(self) -> None:
        super().__init__(
            status_code=503,
            code="EXPORT_QUEUE_UNAVAILABLE",
            message="The export could not be queued (the task queue is unavailable). Start it again later.",
        )


async def enqueue_export(
    db: AsyncSession,
    export: AudiobookExport,
    org_id: uuid.UUID,
) -> AudiobookExport:
    """Commit the QUEUED export and hand it to the ``export_audiobook`` worker."""
    from app.tasks.audiobook_tasks import export_audiobook

    export_id = export.id
    await db.commit()  # the worker reads the export from its own session
    try:
        result = export_audiobook.delay(str(export_id), org_id=str(org_id))
    except BROKER_UNAVAILABLE_ERRORS as exc:
        logger.warning("Broker unavailable; audiobook export %s not queued: %s", export_id, exc)
        export.status = ExportStatus.FAILED
        export.error_message = "The export could not be queued (the task queue is unavailable)."
        await db.commit()
        raise ExportQueueUnavailableError() from exc

    # Under an eager Celery (tests) the task has already run in its own session.
    await db.refresh(export)
    if export.celery_task_id is None:
        export.celery_task_id = result.id
        await db.flush()
    return export


async def list_exports(
    db: AsyncSession,
    audiobook_id: uuid.UUID,
) -> list[AudiobookExport]:
    """List all non-deleted exports for an audiobook."""
    stmt = (
        select(AudiobookExport)
        .where(
            AudiobookExport.audiobook_id == audiobook_id,
            AudiobookExport.deleted_at.is_(None),
        )
        .order_by(AudiobookExport.created_at.desc())
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_export(
    db: AsyncSession,
    export_id: uuid.UUID,
    audiobook_id: uuid.UUID,
) -> AudiobookExport | None:
    """Get a single export by ID, scoped to its audiobook."""
    stmt = select(AudiobookExport).where(
        AudiobookExport.id == export_id,
        AudiobookExport.audiobook_id == audiobook_id,
        AudiobookExport.deleted_at.is_(None),
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


class ExportDownloadError(Exception):
    """The export has no stored object a link can be signed for."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


async def generate_download_url(
    export: AudiobookExport,
) -> dict:
    """Sign a short-lived download link for a completed export's stored file.

    ``file_url`` holds the storage key the export worker wrote. A value that
    is not a storage key (an ``s3://<local path>`` placeholder from before
    exports were stored) gets a clear error instead of a link to nowhere.
    """
    key = export.file_url or ""
    if not ab_storage.is_storage_key(key):
        raise ExportDownloadError(
            409,
            "This export has no stored file (it was recorded by an older version). Start a new export.",
        )
    filename = f"export_{export.id}.{export.format.value}"
    expires_in = ab_storage.DOWNLOAD_URL_TTL_SECONDS
    try:
        url = await asyncio.to_thread(ab_storage.get_audiobook_storage().download_url, key, filename, expires_in)
    except ExportStorageError as exc:
        raise ExportDownloadError(503, "File storage could not sign a download link; try again later.") from exc
    return {
        "download_url": url,
        "expires_at": datetime.now(UTC) + timedelta(seconds=expires_in),
        "filename": filename,
        "file_size_bytes": export.file_size_bytes or 0,
    }
