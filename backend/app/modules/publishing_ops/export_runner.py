"""Run one export job to the end: render, store, record the outcome.

Used by the Celery task ``publishing.finalize_export`` and by the in-request
fallback when the broker is unreachable, so both paths finish a job the same
way: ``ExportJob`` ends ``completed`` (with a storage key, size and a download
route) or ``failed`` (with the reason). Nothing here invents a link.

Idempotent: the storage key is derived from (org, book, format, input
fingerprint), and a job that already completed for that key is returned
unchanged, so a re-run (a Celery redelivery, a retry) neither renders twice
nor leaves a second object behind.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import emit_event
from app.modules.publishing_ops import storage as export_storage
from app.modules.publishing_ops.models import ExportJob

logger = logging.getLogger(__name__)

EVENT_EXPORT_COMPLETED = "publishing.export.completed"
_MAX_ERROR_CHARS = 2000

# Statuses: processing (queued or running) -> completed | failed
STATUS_PROCESSING = "processing"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"


class ExportJobNotFoundError(LookupError):
    """No live export job with that id in that organization."""


def download_route(export_id: uuid.UUID | str) -> str:
    """The authenticated route that mints a short-lived download link."""
    return f"/api/v1/publishing/exports/{export_id}/download"


def build_export_payload(
    *,
    fmt: str,
    book_id: uuid.UUID | str,
    chapters: list[dict[str, Any]],
    title: str,
    authors: list[str] | None,
    language: str,
    style_settings: dict[str, Any] | None,
    include_toc: bool,
    include_cover: bool,
    cover_image_url: str | None,
    trim_size: str,
    isbn: str | None,
    include_isbn_barcode: bool,
) -> dict[str, Any]:
    """Everything that shapes the output, as plain JSON (crosses the Celery wire)."""
    return {
        "format": fmt,
        "book_id": str(book_id),
        "chapters": chapters,
        "title": title,
        "authors": list(authors or []),
        "language": language,
        "style_settings": style_settings,
        "include_toc": include_toc,
        "include_cover": include_cover,
        "cover_image_url": cover_image_url,
        "trim_size": trim_size,
        "isbn": isbn,
        "include_isbn_barcode": include_isbn_barcode,
    }


def render_export(payload: dict[str, Any]) -> bytes:
    """Produce the EPUB or PDF bytes for a payload from :func:`build_export_payload`."""
    from app.modules.publishing_ops.schemas import (
        ChapterInput,
        ExportFormat,
        ExportRequest,
        TemplateStyleSettings,
        TrimSize,
    )

    fmt = payload["format"]
    style = TemplateStyleSettings(**payload["style_settings"]) if payload.get("style_settings") else None
    request = ExportRequest(
        book_id=uuid.UUID(payload["book_id"]),
        format=ExportFormat(fmt),
        chapters=[ChapterInput(**ch) for ch in payload.get("chapters", [])],
        include_toc=payload.get("include_toc", True),
        include_cover=payload.get("include_cover", True),
        cover_image_url=payload.get("cover_image_url"),
        trim_size=TrimSize(payload.get("trim_size") or TrimSize.SIZE_6x9.value),
        isbn=payload.get("isbn"),
        include_isbn_barcode=payload.get("include_isbn_barcode", False),
    )
    if fmt == ExportFormat.EPUB.value:
        from app.modules.publishing_ops.epub_generator import generate_epub

        return generate_epub(
            request,
            title=payload.get("title") or "Untitled",
            authors=payload.get("authors") or None,
            language=payload.get("language") or "en",
            style_settings=style,
        )
    from app.modules.publishing_ops.pdf_generator import generate_pdf_bytes

    return generate_pdf_bytes(
        request,
        title=payload.get("title") or "Untitled",
        authors=payload.get("authors") or None,
        style_settings=style,
    )


def _now() -> datetime:
    return datetime.now(UTC)


# A job still "processing" this long after it started (or was queued) is dead:
# the task's hard time limit is one hour. Such a job may be run again.
STALE_PROCESSING_AFTER = timedelta(hours=2)


def is_stale(job: ExportJob, now: datetime | None = None) -> bool:
    if job.status != STATUS_PROCESSING:
        return False
    since = job.started_at or job.created_at
    if since is None:
        return False
    if since.tzinfo is None:  # SQLite returns naive datetimes; they are UTC
        since = since.replace(tzinfo=UTC)
    return (now or _now()) - since > STALE_PROCESSING_AFTER


def _fail(job: ExportJob, reason: str) -> None:
    job.status = STATUS_FAILED
    job.error = reason[:_MAX_ERROR_CHARS]
    job.message = f"{job.format.upper()} export failed"
    job.completed_at = _now()


async def run_export_job(
    db: AsyncSession,
    *,
    export_id: uuid.UUID,
    org_id: uuid.UUID,
    payload: dict[str, Any],
    raise_storage_errors: bool = False,
) -> ExportJob:
    """Render, store and record one export job; returns the updated row (flushed).

    A rendering error fails the job (re-running the same input would fail the
    same way). A storage error fails it too, unless ``raise_storage_errors``
    -- the Celery task sets it while retries remain, so a transient outage is
    retried instead of reported as final.
    """
    job = (
        await db.execute(
            select(ExportJob).where(
                ExportJob.id == export_id,
                ExportJob.org_id == org_id,
                ExportJob.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if job is None:
        raise ExportJobNotFoundError(str(export_id))

    fingerprint = export_storage.input_fingerprint(payload)
    key = export_storage.export_storage_key(org_id, job.book_id, job.format, fingerprint)

    if job.status == STATUS_COMPLETED and job.storage_key == key:
        logger.info("Export %s already completed at %s; nothing to do", export_id, key)
        return job

    job.status = STATUS_PROCESSING
    job.input_fingerprint = fingerprint
    job.started_at = _now()
    job.completed_at = None
    job.error = None
    job.message = f"{job.format.upper()} export in progress"
    await db.flush()

    try:
        data = await asyncio.to_thread(render_export, payload)
    except Exception as exc:  # any generator failure ends the job, with its reason
        logger.warning("Export %s failed to render: %s", export_id, exc, exc_info=True)
        _fail(job, f"Could not generate the {job.format.upper()}: {exc}")
        await db.flush()
        return job

    try:
        backend = export_storage.get_export_storage()
        await asyncio.to_thread(backend.put, key, data, export_storage.CONTENT_TYPES[job.format])
    except Exception as exc:
        logger.warning("Export %s could not be stored: %s", export_id, exc, exc_info=True)
        if raise_storage_errors:
            job.message = f"{job.format.upper()} export waiting to retry storage"
            await db.flush()
            raise export_storage.ExportStorageError(str(exc)) from exc
        _fail(job, f"Could not store the generated file: {exc}")
        await db.flush()
        return job

    job.status = STATUS_COMPLETED
    job.storage_key = key
    job.file_url = download_route(job.id)
    job.file_size_bytes = len(data)
    job.completed_at = _now()
    job.message = f"{job.format.upper()} export completed"
    await db.flush()

    await emit_event(
        db,
        org_id,
        EVENT_EXPORT_COMPLETED,
        {
            "export_id": str(job.id),
            "book_id": str(job.book_id),
            "format": job.format,
            "file_size_bytes": job.file_size_bytes,
        },
    )
    return job


async def mark_export_failed(db: AsyncSession, *, export_id: uuid.UUID, org_id: uuid.UUID, reason: str) -> None:
    """Record a failure decided outside :func:`run_export_job` (time limit, retries exhausted)."""
    job = (
        await db.execute(
            select(ExportJob).where(
                ExportJob.id == export_id,
                ExportJob.org_id == org_id,
                ExportJob.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if job is None or job.status == STATUS_COMPLETED:
        return
    _fail(job, reason)
    await db.flush()
