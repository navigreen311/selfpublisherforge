"""Celery tasks for audiobook chapter audio generation.

Handles:
- Single chapter TTS generation with post-processing
- Batch generation of all pending chapters in a project
- WebSocket progress events via Redis pub/sub

All tasks emit WebSocket progress events via Redis pub/sub:
- audiobook:{project_id}:events — multiplexed channel carrying typed payloads:
    chapter_generation_started  — { chapter_id, chapter_number }
    chapter_generation_progress — { chapter_id, percent, stage, eta_seconds }
    chapter_generation_complete — { chapter_id, audio_url, duration_seconds, cost_usd, quality_metrics }
    chapter_generation_failed   — { chapter_id, error, retry_available }

Time limit strategy
-------------------
- generate_chapter_audio:  soft=600,  hard=900   (TTS + post-processing per chapter)
- generate_all_chapters:   soft=3300, hard=3600   (orchestrator — queues subtasks)
"""

import asyncio
import concurrent.futures
import contextvars
import json
import logging
import shutil
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.core.tenant import tenant_bypass, tenant_context
from app.database import async_session
from app.models.audiobook import (
    AudiobookChapter,
    AudiobookGenerationJob,
    AudiobookProject,
    AudiobookVoice,
)
from app.modules.audiobook import storage as ab_storage
from app.services.voiceforge.audio_processor import AudioProcessor
from app.services.voiceforge.tts_engine import TTSEngine
from app.tasks import celery_app
from app.tasks.base import OrgScopedTask

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Async helper — matches pattern used in advertising.py, analytics.py, etc.
# ---------------------------------------------------------------------------
def _run_async(coro):
    """Helper to run async code in Celery sync tasks."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# Redis pub/sub helper for WebSocket progress events
# ---------------------------------------------------------------------------
def _publish_event(project_id: str, event_type: str, data: dict):
    """Publish a typed WebSocket event via Redis pub/sub.

    All events for a project are multiplexed onto a single channel so the
    WebSocket handler (VF21) can subscribe once and demux by ``type``.
    """
    import redis

    from app.config import get_settings

    settings = get_settings()
    r = redis.from_url(settings.REDIS_URL)
    from app.modules.audiobook.websocket import progress_channel

    channel = progress_channel(project_id)
    message = json.dumps({"type": event_type, **data})
    r.publish(channel, message)
    r.close()


# ---------------------------------------------------------------------------
# Org-scoped lookups
# ---------------------------------------------------------------------------
# Tasks run inside the logged Celery bypass (app/tasks/__init__.py). Each task
# here acts for exactly one org, so it narrows itself with tenant_context(org_id)
# and every by-id lookup also names that org explicitly: a job or chapter id
# from another org finds nothing.


def _as_uuid(value) -> uuid.UUID | None:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


async def _load_chapter_job(db, job_id, chapter_id, org_id):
    """Return (job, chapter, project) only if all three belong to ``org_id``."""
    job_uuid, chapter_uuid, org_uuid = _as_uuid(job_id), _as_uuid(chapter_id), _as_uuid(org_id)
    if job_uuid is None or chapter_uuid is None or org_uuid is None:
        return None
    row = (
        await db.execute(
            select(AudiobookGenerationJob, AudiobookChapter, AudiobookProject)
            .join(AudiobookChapter, AudiobookChapter.id == AudiobookGenerationJob.chapter_id)
            .join(AudiobookProject, AudiobookProject.id == AudiobookChapter.audiobook_project_id)
            .where(
                AudiobookGenerationJob.id == job_uuid,
                AudiobookChapter.id == chapter_uuid,
                AudiobookGenerationJob.audiobook_project_id == AudiobookProject.id,
                AudiobookProject.org_id == org_uuid,
            )
        )
    ).first()
    if row is None:
        return None
    return row[0], row[1], row[2]


async def _load_project(db, project_id, org_id):
    """Return the project only if it belongs to ``org_id``."""
    project_uuid, org_uuid = _as_uuid(project_id), _as_uuid(org_id)
    if project_uuid is None or org_uuid is None:
        return None
    return (
        await db.execute(
            select(AudiobookProject).where(
                AudiobookProject.id == project_uuid,
                AudiobookProject.org_id == org_uuid,
                AudiobookProject.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()


async def _load_voice(db, voice_id, org_id):
    """A system voice or one of the org's own voices (system voices are shared)."""
    voice_uuid, org_uuid = _as_uuid(voice_id), _as_uuid(org_id)
    if voice_uuid is None or org_uuid is None:
        return None
    with tenant_bypass("audiobook system voices are shared; query filters to system voices + task org"):
        return (
            await db.execute(
                select(AudiobookVoice).where(
                    AudiobookVoice.id == voice_uuid,
                    or_(AudiobookVoice.is_system_voice.is_(True), AudiobookVoice.org_id == org_uuid),
                )
            )
        ).scalar_one_or_none()


# ---------------------------------------------------------------------------
# Task: Generate audio for a single chapter
# ---------------------------------------------------------------------------
@celery_app.task(
    name="app.tasks.audiobook_tasks.generate_chapter_audio",
    base=OrgScopedTask,
    # A storage outage while uploading the chapter is worth retrying.
    transient_errors=("app.modules.publishing_ops.storage.ExportStorageError",),
    bind=True,
    max_retries=3,
    soft_time_limit=600,
    time_limit=900,
)
def generate_chapter_audio(self, job_id: str, chapter_id: str, org_id: str | None = None):
    """Generate TTS audio for a single chapter.

    Steps:
    1. Load chapter text from DB
    2. Generate TTS via provider (Coqui XTTS, ElevenLabs, etc.)
    3. Post-process audio (normalize, noise gate, room tone, format convert)
    4. Upload through the platform storage service (chapter.audio_url = storage key)
    5. Generate waveform peaks for UI visualisation
    6. Update DB records (chapter + job)
    7. Emit completion event
    """
    if not org_id:
        # Enqueued without an org (an older message): refuse rather than look
        # the ids up across every organization.
        logger.error("generate_chapter_audio refused: no org_id (job=%s, chapter=%s)", job_id, chapter_id)
        return
    logger.info("Starting chapter audio generation (job=%s, chapter=%s)", job_id, chapter_id)
    _run_async(_generate_chapter_async(self, job_id, chapter_id, org_id))
    logger.info("Chapter audio generation completed (job=%s, chapter=%s)", job_id, chapter_id)


async def _generate_chapter_async(task, job_id: str, chapter_id: str, org_id: str):
    """Async implementation of single-chapter TTS generation."""
    with tenant_context(org_id):
        await _generate_chapter_in_org(task, job_id, chapter_id, org_id)


async def _generate_chapter_in_org(task, job_id: str, chapter_id: str, org_id: str):
    async with async_session() as db:
        loaded = await _load_chapter_job(db, job_id, chapter_id, org_id)
        if loaded is None:
            logger.warning(
                "generate_chapter_audio: job %s / chapter %s not found in org %s; nothing to do",
                job_id,
                chapter_id,
                org_id,
            )
            return
        job, chapter, project = loaded
        project_id = str(project.id)

        try:
            # Mark in-progress
            job.status = "processing"
            job.started_at = datetime.now(UTC)
            chapter.status = "generating"
            chapter.generation_attempts += 1
            await db.commit()

            _publish_event(
                project_id,
                "chapter_generation_started",
                {
                    "chapter_id": str(chapter.id),
                    "chapter_number": chapter.chapter_number,
                },
            )

            # ------------------------------------------------------------------
            # Step 1: Resolve text (prefer SSML over plain text)
            # ------------------------------------------------------------------
            text = chapter.ssml_text or chapter.source_text

            # ------------------------------------------------------------------
            # Step 2: Resolve voice and provider
            # ------------------------------------------------------------------
            voice_id = str(chapter.voice_id or project.narrator_voice_id)
            voice = await _load_voice(db, chapter.voice_id or project.narrator_voice_id, org_id)
            provider = voice.provider if voice else "coqui_xtts"

            # ------------------------------------------------------------------
            # Step 3: Generate TTS
            # ------------------------------------------------------------------
            _publish_event(
                project_id,
                "chapter_generation_progress",
                {
                    "chapter_id": str(chapter.id),
                    "percent": 20,
                    "stage": "tts_generating",
                    "eta_seconds": 120,
                },
            )

            tts = TTSEngine()
            audio_result = await tts.generate_speech(text, voice_id, provider, chapter.generation_params or {})

            # ------------------------------------------------------------------
            # Step 4: Post-process audio
            # ------------------------------------------------------------------
            _publish_event(
                project_id,
                "chapter_generation_progress",
                {
                    "chapter_id": str(chapter.id),
                    "percent": 60,
                    "stage": "post_processing",
                    "eta_seconds": 60,
                },
            )

            processor = AudioProcessor()
            processed = processor.normalize(audio_result.audio_path)
            processed = processor.apply_noise_gate(processed.audio_path)
            processed = processor.add_room_tone(processed.audio_path)
            processed = processor.convert_format(
                processed.audio_path,
                target_format=project.output_format or "mp3",
            )

            # ------------------------------------------------------------------
            # Step 5: Upload to storage
            # ------------------------------------------------------------------
            _publish_event(
                project_id,
                "chapter_generation_progress",
                {
                    "chapter_id": str(chapter.id),
                    "percent": 85,
                    "stage": "uploading",
                    "eta_seconds": 15,
                },
            )
            audio_format = (project.output_format or "mp3").lower()
            audio_url = ab_storage.chapter_audio_key(org_id, project.id, chapter.id, audio_format)
            await asyncio.to_thread(
                ab_storage.store_file,
                audio_url,
                Path(processed.audio_path),
                ab_storage.content_type_for(audio_format),
            )

            # ------------------------------------------------------------------
            # Step 6: Generate waveform data for UI
            # ------------------------------------------------------------------
            waveform = processor.generate_waveform(processed.audio_path)

            # ------------------------------------------------------------------
            # Step 7: Persist results
            # ------------------------------------------------------------------
            chapter.status = "review"
            chapter.audio_url = audio_url
            chapter.duration_seconds = processed.duration_seconds
            chapter.file_size_bytes = processed.file_size_bytes
            chapter.waveform_data = {
                "peaks": waveform.peaks,
                "duration": waveform.duration_seconds,
            }
            chapter.quality_metrics = {
                "rms_db": processed.rms_db,
                "peak_db": processed.peak_db,
                "noise_floor_db": processed.noise_floor_db,
            }
            chapter.cost_usd = audio_result.cost_usd

            job.status = "completed"
            job.completed_at = datetime.now(UTC)
            job.cost_usd = audio_result.cost_usd
            job.output = {
                "audio_url": audio_url,
                "duration": processed.duration_seconds,
            }

            await db.commit()

            _publish_event(
                project_id,
                "chapter_generation_complete",
                {
                    "chapter_id": str(chapter.id),
                    "audio_url": audio_url,
                    "duration_seconds": processed.duration_seconds,
                    "cost_usd": float(audio_result.cost_usd),
                    "quality_metrics": chapter.quality_metrics,
                },
            )

            await tts.close()

        except SoftTimeLimitExceeded:
            await db.rollback()
            logger.warning(
                "generate_chapter_audio hit soft time limit (job=%s, chapter=%s)",
                job_id,
                chapter_id,
            )
            raise
        except Exception as e:
            await db.rollback()
            logger.error("Chapter generation failed: %s", e, exc_info=True)

            # Update status in a fresh transaction
            try:
                chapter.status = "failed"
                job.status = "failed"
                job.error_message = str(e)
                job.retry_count += 1
                await db.commit()

                _publish_event(
                    project_id,
                    "chapter_generation_failed",
                    {
                        "chapter_id": str(chapter.id),
                        "error": str(e),
                        "retry_available": job.retry_count < job.max_retries,
                    },
                )
            except SQLAlchemyError:
                logger.error(
                    "Failed to update failure status for chapter %s",
                    chapter_id,
                    exc_info=True,
                )

            if job.retry_count < job.max_retries:
                raise task.retry(exc=e) from e


# ---------------------------------------------------------------------------
# Task: Orchestrate generation for all pending chapters in a project
# ---------------------------------------------------------------------------
@celery_app.task(
    name="app.tasks.audiobook_tasks.generate_all_chapters",
    base=OrgScopedTask,
    bind=True,
    max_retries=1,
    soft_time_limit=3300,
    time_limit=3600,
)
def generate_all_chapters(self, project_id: str, parallel: bool = False, org_id: str | None = None):
    """Queue generation jobs for all pending chapters in a project.

    Creates an ``AudiobookGenerationJob`` per chapter and dispatches
    ``generate_chapter_audio`` subtasks.  When ``parallel=True`` all
    subtasks fire immediately; otherwise they are chained sequentially.
    """
    if not org_id:
        logger.error("generate_all_chapters refused: no org_id (project=%s)", project_id)
        return
    logger.info("Queuing chapter generation for project %s (parallel=%s)", project_id, parallel)
    _run_async(_generate_all_async(project_id, parallel, org_id))
    logger.info("All chapter generation jobs queued for project %s", project_id)


async def _generate_all_async(project_id: str, parallel: bool, org_id: str):
    """Async implementation of batch chapter queuing."""
    with tenant_context(org_id):
        await _generate_all_in_org(project_id, parallel, org_id)


async def _generate_all_in_org(project_id: str, parallel: bool, org_id: str):
    async with async_session() as db:
        project = await _load_project(db, project_id, org_id)
        if project is None:
            logger.warning("generate_all_chapters: project %s not found in org %s", project_id, org_id)
            return
        try:
            chapters = (
                (
                    await db.execute(
                        select(AudiobookChapter)
                        .where(
                            AudiobookChapter.audiobook_project_id == project.id,
                            AudiobookChapter.status == "pending",
                        )
                        .order_by(AudiobookChapter.chapter_number)
                    )
                )
                .scalars()
                .all()
            )

            if not chapters:
                logger.info("No pending chapters found for project %s", project_id)
                return

            _publish_event(
                project_id,
                "batch_generation_started",
                {
                    "total_chapters": len(chapters),
                    "parallel": parallel,
                },
            )

            for ch in chapters:
                job = AudiobookGenerationJob(
                    audiobook_project_id=project.id,
                    chapter_id=ch.id,
                    job_type="chapter_generate",
                    status="queued",
                )
                db.add(job)
                await db.flush()

                generate_chapter_audio.delay(str(job.id), str(ch.id), org_id=str(org_id))

            await db.commit()

            logger.info(
                "Queued %d chapter generation jobs for project %s",
                len(chapters),
                project_id,
            )

        except SoftTimeLimitExceeded:
            await db.rollback()
            logger.warning(
                "generate_all_chapters hit soft time limit (project=%s)",
                project_id,
            )
            raise
        except Exception as e:
            await db.rollback()
            logger.error("Batch chapter queuing failed for project %s: %s", project_id, e)
            raise


# ---------------------------------------------------------------------------
# Task: Export an audiobook (assemble chapter audio -> one file in storage)
# ---------------------------------------------------------------------------
# Container/codec settings handed to pydub (ffmpeg) per ExportFormat. WAV is
# written natively; MP3, M4B (AAC in an MPEG-4 "ipod" container) and FLAC need
# ffmpeg on the worker, and a missing encoder fails the export with a message.
_EXPORT_ENCODINGS: dict[str, dict] = {
    "mp3": {"format": "mp3", "bitrate": "192k"},
    "m4b": {"format": "ipod", "codec": "aac", "bitrate": "128k", "parameters": ["-brand", "M4B "]},
    "flac": {"format": "flac"},
    "wav": {"format": "wav"},
}


class ExportInputError(RuntimeError):
    """The export cannot be assembled from what the project has (permanent)."""


def _run_in_fresh_loop(coro):
    """Run *coro* on a fresh event loop, also when called from inside one.

    In a worker there is no running loop. Under an eager Celery inside an
    async caller (the API route in tests) there is, so the coroutine runs on a
    helper thread with a copy of this context (the task's tenant scope).
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return _run_async(coro)
    ctx = contextvars.copy_context()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(ctx.run, _run_async, coro).result()


def _assemble_export(audio_urls: list[str], fmt: str) -> bytes:
    """Concatenate the chapters' stored audio, in order, into one *fmt* file."""
    from pydub import AudioSegment

    encoding = _EXPORT_ENCODINGS.get(fmt)
    if encoding is None:
        raise ExportInputError(f"Unsupported export format: {fmt}")
    workdir = Path(tempfile.mkdtemp(prefix="ab_export_"))
    try:
        combined = AudioSegment.empty()
        for value in audio_urls:
            combined += AudioSegment.from_file(str(ab_storage.fetch_to_local(value, temp_dir=workdir)))
        if len(combined) == 0:
            raise ExportInputError("The chapter audio is empty; there is nothing to export.")
        out = workdir / f"export.{fmt}"
        combined.export(str(out), **encoding)
        data = out.read_bytes()
        if not data:
            raise ExportInputError(f"The {fmt.upper()} encoder produced an empty file.")
        return data
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def _load_export(db, export_id, org_id):
    """Return (export, audiobook) only if the export's audiobook belongs to ``org_id``."""
    from app.modules.audiobook.models import Audiobook, AudiobookExport

    export_uuid, org_uuid = _as_uuid(export_id), _as_uuid(org_id)
    if export_uuid is None or org_uuid is None:
        return None
    row = (
        await db.execute(
            select(AudiobookExport, Audiobook)
            .join(Audiobook, Audiobook.id == AudiobookExport.audiobook_id)
            .where(
                AudiobookExport.id == export_uuid,
                AudiobookExport.deleted_at.is_(None),
                Audiobook.org_id == org_uuid,
            )
        )
    ).first()
    return None if row is None else (row[0], row[1])


async def _export_chapter_audio(db, project) -> list[str]:
    """The storage locations of every chapter, in order; refuse an incomplete book."""
    chapters = (
        (
            await db.execute(
                select(AudiobookChapter)
                .where(
                    AudiobookChapter.audiobook_project_id == project.id,
                    AudiobookChapter.deleted_at.is_(None),
                )
                .order_by(AudiobookChapter.chapter_number)
            )
        )
        .scalars()
        .all()
    )
    if not chapters:
        raise ExportInputError("The audiobook has no chapters to export.")
    missing = [ch.chapter_number for ch in chapters if ch.status != "approved" or not ch.audio_url]
    if missing:
        listed = ", ".join(str(n) for n in missing)
        raise ExportInputError(f"Every chapter needs approved audio before export; not ready: chapter(s) {listed}.")
    return [ch.audio_url for ch in chapters]


@celery_app.task(
    name="app.tasks.audiobook_tasks.export_audiobook",
    base=OrgScopedTask,
    # Storage outages ("bucket unreachable") are worth retrying.
    transient_errors=("app.modules.publishing_ops.storage.ExportStorageError",),
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
    soft_time_limit=1800,
    time_limit=3600,
)
def export_audiobook(self, export_id: str, org_id: str | None = None) -> dict:
    """Assemble an AudiobookExport and store it. Safe to redeliver.

    QUEUED -> PROCESSING -> COMPLETED (``file_url`` = storage key,
    ``file_size_bytes``, ``celery_task_id``) or FAILED with ``error_message``.
    A completed export is never rebuilt or uploaded again; the storage key is
    deterministic per export, so a retry after a lost commit overwrites the
    same object.
    """
    from app.modules.publishing_ops.storage import ExportStorageError

    if not org_id:
        logger.error("export_audiobook refused: no org_id (export=%s)", export_id)
        return {"export_id": export_id, "status": "refused"}
    retries_left = (self.request.retries or 0) < (self.max_retries or 0)
    try:
        result: dict = _run_in_fresh_loop(_export_async(export_id, org_id, self.request.id, retries_left))
        return result
    except ExportStorageError as exc:
        raise self.retry(exc=exc) from exc
    except SoftTimeLimitExceeded:
        logger.warning("export_audiobook hit the soft time limit (export=%s)", export_id)
        _run_in_fresh_loop(_mark_export_failed(export_id, org_id, "The export took too long and was stopped."))
        raise


async def _export_async(export_id: str, org_id: str, task_id: str | None, retries_left: bool) -> dict:
    with tenant_context(org_id):
        return await _export_in_org(export_id, org_id, task_id, retries_left)


async def _export_in_org(export_id: str, org_id: str, task_id: str | None, retries_left: bool) -> dict:
    from app.modules.audiobook.models import ExportStatus
    from app.modules.publishing_ops.storage import ExportStorageError

    async with async_session() as db:
        loaded = await _load_export(db, export_id, org_id)
        if loaded is None:
            logger.warning("export_audiobook: export %s not found in org %s; nothing to do", export_id, org_id)
            return {"export_id": export_id, "status": "not_found"}
        export, audiobook = loaded

        if export.status == ExportStatus.COMPLETED and export.file_url:
            # Already built and stored (a redelivery or a repeat enqueue).
            return {"export_id": export_id, "status": "completed", "file_url": export.file_url, "skipped": True}

        export.status = ExportStatus.PROCESSING
        export.celery_task_id = task_id or export.celery_task_id
        export.error_message = None
        await db.commit()

        fmt = export.format.value
        try:
            # The export-side Audiobook row shares its id with the AudiobookProject
            # it was started for (see service_export.resolve_audiobook_for_export).
            project = await _load_project(db, audiobook.id, org_id)
            if project is None:
                raise ExportInputError("This export is not linked to an audiobook project with chapter audio.")
            audio_urls = await _export_chapter_audio(db, project)
            data = await asyncio.to_thread(_assemble_export, audio_urls, fmt)
            key = ab_storage.export_key(org_id, project.id, export.id, fmt)
            size = await asyncio.to_thread(ab_storage.store_bytes, key, data, ab_storage.content_type_for(fmt))
        except SoftTimeLimitExceeded:
            raise
        except SQLAlchemyError:
            await db.rollback()
            raise
        except ExportStorageError as exc:
            if retries_left:
                export.error_message = f"File storage was unavailable; retrying. ({exc})"
                await db.commit()
                raise
            return await _fail_export(db, export, f"File storage was unavailable: {exc}")
        except ab_storage.LegacyAudioUnavailableError as exc:
            return await _fail_export(db, export, str(exc))
        except ExportInputError as exc:
            return await _fail_export(db, export, str(exc))
        except Exception as exc:  # decode/encode failures, missing ffmpeg, unreadable audio
            logger.warning("export_audiobook %s failed to assemble: %s", export_id, exc, exc_info=True)
            return await _fail_export(db, export, f"Assembling the {fmt.upper()} file failed: {exc}")

        export.status = ExportStatus.COMPLETED
        export.file_url = key
        export.file_size_bytes = size
        export.error_message = None
        await db.commit()
        logger.info("Audiobook export %s stored at %s (%d bytes)", export_id, key, size)
        return {"export_id": export_id, "status": "completed", "file_url": key, "file_size_bytes": size}


async def _fail_export(db, export, message: str) -> dict:
    from app.modules.audiobook.models import ExportStatus

    export.status = ExportStatus.FAILED
    export.error_message = message[:2000]
    await db.commit()
    return {"export_id": str(export.id), "status": "failed", "error": export.error_message}


async def _mark_export_failed(export_id: str, org_id: str, message: str) -> None:
    with tenant_context(org_id):
        async with async_session() as db:
            loaded = await _load_export(db, export_id, org_id)
            if loaded is not None:
                await _fail_export(db, loaded[0], message)


# ─── Periodic Task Schedule ──────────────────────────────────────────────────
# Beat schedules are registered centrally in app.tasks.scheduler.CELERY_BEAT_SCHEDULE
# Audiobook tasks are event-driven (on-demand), so no beat entries are needed.
