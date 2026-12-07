"""Business logic for audiobook mastering and ACX compliance validation."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundError

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Lazy model access (avoids circular imports & N806 lint violations)
# ---------------------------------------------------------------------------


def _project_model():
    from app.models.audiobook import AudiobookProject

    return AudiobookProject


def _chapter_model():
    from app.models.audiobook import AudiobookChapter

    return AudiobookChapter


def _job_model():
    from app.models.audiobook import AudiobookGenerationJob

    return AudiobookGenerationJob


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _get_project_or_404(
    db: AsyncSession,
    project_id: UUID,
    org_id: UUID,
):
    """Fetch an audiobook project, verifying it belongs to the org.

    Another org's project raises NotFoundError (404), not 403, so the caller
    cannot tell it exists.
    """
    model = _project_model()
    query = select(model).where(
        model.id == project_id,
        model.org_id == org_id,
        model.deleted_at.is_(None),
    )
    result = await db.execute(query)
    project = result.scalar_one_or_none()

    if not project:
        raise NotFoundError("Audiobook project")

    return project


# ---------------------------------------------------------------------------
# Start mastering
# ---------------------------------------------------------------------------


async def start_mastering(
    db: AsyncSession,
    project_id: UUID,
    org_id: UUID,
    options: dict,
) -> dict:
    """Start the mastering pipeline.

    Steps:
        1. Verify project exists and belongs to org
        2. Verify all chapters have audio (status = approved)
        3. Create an AudiobookGenerationJob with job_type='master_merge'
        4. Dispatch Celery task: master_audiobook_task.delay(str(job.id))
        5. Update project status to 'mastering'
        6. Return job info {job_id, status, project_id}
    """
    project = await _get_project_or_404(db, project_id, org_id)

    # Verify all chapters are approved
    chapter_cls = _chapter_model()
    query = select(chapter_cls).where(
        chapter_cls.audiobook_project_id == project_id,
        chapter_cls.deleted_at.is_(None),
    )
    result = await db.execute(query)
    chapters = result.scalars().all()

    if not chapters:
        raise AppException(
            status_code=422,
            code="NO_CHAPTERS",
            message="Project has no chapters to master.",
        )

    unapproved = [ch for ch in chapters if ch.status != "approved"]
    if unapproved:
        raise AppException(
            status_code=422,
            code="CHAPTERS_NOT_APPROVED",
            message=(
                f"{len(unapproved)} chapter(s) have not been approved. "
                "All chapters must be approved before mastering."
            ),
        )

    # Create mastering job
    job = _job_model()(
        audiobook_project_id=project_id,
        job_type="master_merge",
        status="queued",
        priority=3,
        input_params=options or {},
    )
    db.add(job)
    await db.flush()

    # Dispatch Celery task (lazy import to avoid circular deps)
    from app.tasks.mastering_tasks import master_audiobook_task

    task = master_audiobook_task.delay(str(job.id), str(project_id), org_id=str(org_id))
    job.celery_task_id = task.id
    await db.flush()

    # Update project status
    project.status = "mastering"
    project.updated_at = datetime.now(UTC)

    logger.info(
        "Started mastering pipeline: project=%s job=%s celery_task=%s",
        project_id,
        job.id,
        task.id,
    )

    return {
        "job_id": str(job.id),
        "status": job.status,
        "project_id": str(project_id),
    }


# ---------------------------------------------------------------------------
# Get mastering status
# ---------------------------------------------------------------------------


async def get_mastering_status(
    db: AsyncSession,
    project_id: UUID,
    org_id: UUID,
) -> dict:
    """Get the latest mastering job status.

    Queries AudiobookGenerationJob where project_id and job_type='master_merge',
    ordered by created_at desc, returning the most recent.
    """
    await _get_project_or_404(db, project_id, org_id)

    job_cls = _job_model()
    query = (
        select(job_cls)
        .where(
            job_cls.audiobook_project_id == project_id,
            job_cls.job_type == "master_merge",
        )
        .order_by(job_cls.created_at.desc())
        .limit(1)
    )
    result = await db.execute(query)
    job = result.scalar_one_or_none()

    if not job:
        raise NotFoundError("Mastering job")

    return {
        "job_id": str(job.id),
        "status": job.status,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
        "output": job.output,
    }


# ---------------------------------------------------------------------------
# ACX validation
# ---------------------------------------------------------------------------


def _local_audio_path(audio_url: str):
    """Return a local file holding a chapter's stored audio.

    A storage key (``audiobooks/...``) is read from the platform storage into a
    temporary file. A pre-storage ``s3://<local path>`` row is used in place
    when that file exists on this machine, and otherwise raises a clear
    ``LegacyAudioUnavailableError`` (see ``audiobook/storage.py``).
    """
    from app.modules.audiobook.storage import fetch_to_local

    return fetch_to_local(audio_url)


def _check_issue(check: dict) -> str:
    name = check.get("name") or "Check"
    if check.get("message"):
        return str(check["message"])
    actual, expected = check.get("actual"), check.get("expected")
    if actual is not None or expected is not None:
        return f"{name}: measured {actual}, ACX requires {expected}."
    return f"{name} failed."


def _measure_chapter(ch) -> dict:
    """Validate one chapter's audio; never report a pass that was not measured."""
    base = {"chapter_id": str(ch.id), "chapter_number": ch.chapter_number}

    if not ch.audio_url:
        return {
            **base,
            "passed": False,
            "validated": False,
            "status": "no_audio",
            "issues": ["No audio file available for validation."],
        }

    from app.modules.audiobook.storage import LegacyAudioUnavailableError, is_storage_key

    audio_path = None
    try:
        from app.services.voiceforge.audio_processor import AudioProcessor

        audio_path = _local_audio_path(ch.audio_url)
        acx_result = AudioProcessor().validate_acx(audio_path)
    except Exception as exc:  # any read/decode failure means "not measured"
        logger.warning("ACX validation could not read audio for chapter %s: %s", ch.id, exc)
        reason = (
            str(exc)
            if isinstance(exc, LegacyAudioUnavailableError)
            else "the chapter's audio file could not be read, so it was not measured."
        )
        return {
            **base,
            "passed": False,
            "validated": False,
            "status": "not_validated",
            "issues": [f"Not validated: {reason}"],
        }
    finally:
        if audio_path is not None and is_storage_key(ch.audio_url):
            audio_path.unlink(missing_ok=True)  # the temporary copy read from storage

    checks = getattr(acx_result, "checks", None) or []
    issues = [_check_issue(c) for c in checks if not c.get("passed", False)]
    passed = bool(acx_result.overall_pass) and not issues
    return {
        **base,
        "passed": passed,
        "validated": True,
        "status": "passed" if passed else "failed",
        "issues": issues,
    }


async def validate_acx(
    db: AsyncSession,
    project_id: UUID,
    org_id: UUID,
) -> dict:
    """Run ACX compliance validation on all chapter audio.

    ACX specs:
        - Peak: <= -3 dB
        - RMS: -23 to -18 dB
        - Noise floor: < -60 dB
        - Sample rate: 44100 Hz
        - Bit rate: 192 kbps MP3
        - Channels: mono

    A chapter whose audio is missing or cannot be read is reported as
    ``validated: False`` / ``passed: False``. The project passes only when every
    chapter was measured and met every check; otherwise ``passed`` is False and,
    if anything went unmeasured, ``validated`` is False too.
    """
    await _get_project_or_404(db, project_id, org_id)

    chapter_cls = _chapter_model()
    query = (
        select(chapter_cls)
        .where(
            chapter_cls.audiobook_project_id == project_id,
            chapter_cls.deleted_at.is_(None),
        )
        .order_by(chapter_cls.chapter_number)
    )
    result = await db.execute(query)
    chapters = result.scalars().all()

    if not chapters:
        raise AppException(
            status_code=422,
            code="NO_CHAPTERS",
            message="Project has no chapters to validate.",
        )

    # Reading stored audio is blocking I/O (storage + decode): keep it off the loop.
    chapter_results = [await asyncio.to_thread(_measure_chapter, ch) for ch in chapters]

    total_count = len(chapter_results)
    passed_count = sum(1 for r in chapter_results if r["passed"])
    unmeasured = sum(1 for r in chapter_results if not r["validated"])
    all_validated = unmeasured == 0
    overall_pass = all_validated and passed_count == total_count

    logger.info(
        "ACX validation complete: project=%s passed=%d/%d not_validated=%d overall=%s",
        project_id,
        passed_count,
        total_count,
        unmeasured,
        overall_pass,
    )

    return {
        "passed": overall_pass,
        "validated": all_validated,
        "chapters": chapter_results,
        "summary": {
            "total": total_count,
            "passed": passed_count,
            "failed": total_count - passed_count - unmeasured,
            "not_validated": unmeasured,
            "specs": {
                "peak_db": "<= -3 dB",
                "rms_db": "-23 to -18 dB",
                "noise_floor_db": "< -60 dB",
                "sample_rate": "44100 Hz",
                "bit_rate": "192 kbps",
                "channels": "mono",
            },
        },
    }
