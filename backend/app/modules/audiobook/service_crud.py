"""Service layer for audiobook project CRUD operations."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.audiobook import AudiobookChapter, AudiobookProject
from app.models.content import Chapter, Manuscript
from app.models.project import Book, Project
from app.modules.ai_writing.tiptap_converter import tiptap_to_text

logger = logging.getLogger(__name__)


# ── Create ────────────────────────────────────────────────────────────────


async def create_project(
    db: AsyncSession,
    org_id: uuid.UUID,
    data: dict,
) -> AudiobookProject:
    """Create a new audiobook project linked to a book.

    - Validate book_id belongs to org
    - Auto-populate chapters from the book's manuscript chapters
    - Set initial status to 'draft'
    - Calculate estimated word count from chapters
    """
    book_id = data["book_id"]

    # Validate book belongs to org via Project
    book_stmt = (
        select(Book)
        .join(Project, Book.project_id == Project.id)
        .where(
            Book.id == book_id,
            Project.org_id == org_id,
            Book.deleted_at.is_(None),
            Project.deleted_at.is_(None),
        )
    )
    result = await db.execute(book_stmt)
    book = result.scalar_one_or_none()
    if not book:
        raise ValueError(f"Book {book_id} not found or does not belong to this org")

    # Create the project
    project = AudiobookProject(
        org_id=org_id,
        book_id=book_id,
        title=data.get("title") or book.title,
        status="draft",
        narrator_voice_id=data.get("narrator_voice_id"),
        character_voices=data.get("character_voices", {}),
        narration_style=data.get("narration_style", {}),
        output_format=data.get("output_format", "mp3"),
        sample_rate=data.get("sample_rate", 44100),
        bit_rate=data.get("bit_rate", 192),
        channels=data.get("channels", 1),
        target_platform=data.get("target_platform", "acx"),
        settings=data.get("settings", {}),
        created_by=data.get("created_by"),
    )
    db.add(project)
    await db.flush()

    # Auto-populate chapters from the book's manuscript chapters
    manuscript_stmt = (
        select(Manuscript)
        .where(
            Manuscript.book_id == book_id,
            Manuscript.deleted_at.is_(None),
        )
        .order_by(Manuscript.created_at.desc())
        .limit(1)
    )
    ms_result = await db.execute(manuscript_stmt)
    manuscript = ms_result.scalar_one_or_none()

    total_word_count = 0
    chapter_count = 0

    if manuscript:
        chapter_stmt = (
            select(Chapter)
            .where(
                Chapter.manuscript_id == manuscript.id,
                Chapter.deleted_at.is_(None),
            )
            .order_by(Chapter.order_index)
        )
        ch_result = await db.execute(chapter_stmt)
        chapters = list(ch_result.scalars().all())

        for ch in chapters:
            source_text = tiptap_to_text(ch.content)
            word_count = ch.word_count or len(source_text.split())
            ab_chapter = AudiobookChapter(
                audiobook_project_id=project.id,
                chapter_id=ch.id,
                chapter_number=ch.order_index + 1,
                chapter_title=ch.title,
                source_text=source_text,
                word_count=word_count,
                status="pending",
            )
            db.add(ab_chapter)
            total_word_count += word_count
            chapter_count += 1

    project.total_chapters = chapter_count
    project.metadata_ = {
        **(project.metadata_ or {}),
        "estimated_word_count": total_word_count,
    }

    await db.commit()
    await db.refresh(project)
    return project


# ── List ──────────────────────────────────────────────────────────────────


async def list_projects(
    db: AsyncSession,
    org_id: uuid.UUID,
    page: int = 1,
    per_page: int = 20,
    status: str | None = None,
) -> dict:
    """List audiobook projects for an org with pagination.

    - Filter by org_id, optional status filter
    - Exclude soft-deleted
    - Order by created_at desc
    - Return {items: [...], total: int, page: int, per_page: int}
    """
    base = select(AudiobookProject).where(
        AudiobookProject.org_id == org_id,
        AudiobookProject.deleted_at.is_(None),
    )
    if status:
        base = base.where(AudiobookProject.status == status)

    # Total count
    count_stmt = select(func.count()).select_from(base.subquery())
    total = (await db.execute(count_stmt)).scalar() or 0

    # Paginated items
    offset = (page - 1) * per_page
    items_stmt = base.order_by(AudiobookProject.created_at.desc()).offset(offset).limit(per_page)
    result = await db.execute(items_stmt)
    items = list(result.scalars().all())

    return {
        "items": items,
        "total": total,
        "page": page,
        "per_page": per_page,
    }


# ── Get ───────────────────────────────────────────────────────────────────


async def get_project(
    db: AsyncSession,
    project_id: uuid.UUID,
    org_id: uuid.UUID,
) -> AudiobookProject | None:
    """Get a single project with its chapters loaded.

    - Use selectinload for chapters relationship
    - Filter by org_id for tenant isolation
    """
    stmt = (
        select(AudiobookProject)
        .options(selectinload(AudiobookProject.chapters))
        .where(
            AudiobookProject.id == project_id,
            AudiobookProject.org_id == org_id,
            AudiobookProject.deleted_at.is_(None),
        )
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


# ── Update ────────────────────────────────────────────────────────────────

_UPDATABLE_FIELDS = frozenset(
    {
        "title",
        "narrator_voice_id",
        "character_voices",
        "narration_style",
        "output_format",
        "sample_rate",
        "bit_rate",
        "channels",
        "target_platform",
        "settings",
    }
)


async def update_project(
    db: AsyncSession,
    project_id: uuid.UUID,
    org_id: uuid.UUID,
    data: dict,
) -> AudiobookProject | None:
    """Update project settings.

    - Only update fields that are provided (partial update)
    - Can update: title, narrator_voice_id, character_voices, narration_style,
      output_format, sample_rate, bit_rate, channels, target_platform, settings
    """
    stmt = select(AudiobookProject).where(
        AudiobookProject.id == project_id,
        AudiobookProject.org_id == org_id,
        AudiobookProject.deleted_at.is_(None),
    )
    result = await db.execute(stmt)
    project = result.scalar_one_or_none()
    if not project:
        return None

    for field, value in data.items():
        if field in _UPDATABLE_FIELDS:
            setattr(project, field, value)

    await db.commit()
    await db.refresh(project)
    return project


# ── Delete ────────────────────────────────────────────────────────────────


async def delete_project(
    db: AsyncSession,
    project_id: uuid.UUID,
    org_id: uuid.UUID,
) -> bool:
    """Soft-delete a project.

    - Set deleted_at timestamp
    - Return True if found and deleted, False if not found
    """
    stmt = select(AudiobookProject).where(
        AudiobookProject.id == project_id,
        AudiobookProject.org_id == org_id,
        AudiobookProject.deleted_at.is_(None),
    )
    result = await db.execute(stmt)
    project = result.scalar_one_or_none()
    if not project:
        return False

    project.deleted_at = datetime.now(UTC)
    await db.commit()
    return True


# Create from Wizard


async def create_project_from_wizard(
    db: AsyncSession,
    org_id: uuid.UUID,
    data: dict,
) -> AudiobookProject:
    manuscript_id = data["manuscript_id"]
    voice_id = data["voice_id"]
    tier = data["tier"]
    platform = data.get("platform", "acx")
    speed = data.get("speed", 1.0)
    style = data.get("style", "neutral")
    budget = data.get("budget")

    manuscript_stmt = (
        select(Manuscript)
        .join(Book, Manuscript.book_id == Book.id)
        .join(Project, Book.project_id == Project.id)
        .where(
            Manuscript.id == manuscript_id,
            Project.org_id == org_id,
            Manuscript.deleted_at.is_(None),
            Book.deleted_at.is_(None),
            Project.deleted_at.is_(None),
        )
    )
    result = await db.execute(manuscript_stmt)
    manuscript = result.scalar_one_or_none()
    if not manuscript:
        raise ValueError(f"Manuscript {manuscript_id} not found or does not belong to this org")

    book = manuscript.book

    tier_settings = {
        "free": {
            "output_format": "mp3",
            "sample_rate": 22050,
            "bit_rate": 64,
            "cost_multiplier": 1.0,
        },
        "standard": {
            "output_format": "mp3",
            "sample_rate": 44100,
            "bit_rate": 128,
            "cost_multiplier": 1.5,
        },
        "premium": {
            "output_format": "m4b",
            "sample_rate": 48000,
            "bit_rate": 256,
            "cost_multiplier": 2.5,
        },
    }
    tier_config = tier_settings.get(tier, tier_settings["standard"])

    project = AudiobookProject(
        org_id=org_id,
        book_id=book.id,
        title=data.get("title") or book.title,
        status="draft",
        narrator_voice_id=voice_id,
        narration_style={"style": style, "speed": speed},
        output_format=tier_config["output_format"],
        sample_rate=tier_config["sample_rate"],
        bit_rate=tier_config["bit_rate"],
        channels=1,
        target_platform=platform,
        settings={
            **data.get("settings", {}),
            "tier": tier,
            "budget": budget,
        },
        created_by=data.get("created_by"),
    )
    db.add(project)
    await db.flush()

    chapter_stmt = (
        select(Chapter)
        .where(
            Chapter.manuscript_id == manuscript_id,
            Chapter.deleted_at.is_(None),
        )
        .order_by(Chapter.order_index)
    )
    ch_result = await db.execute(chapter_stmt)
    chapters = list(ch_result.scalars().all())

    total_word_count = 0
    chapter_count = 0

    for ch in chapters:
        source_text = tiptap_to_text(ch.content)
        word_count = ch.word_count or len(source_text.split())
        ab_chapter = AudiobookChapter(
            audiobook_project_id=project.id,
            chapter_id=ch.id,
            chapter_number=ch.order_index + 1,
            chapter_title=ch.title,
            source_text=source_text,
            word_count=word_count,
            status="pending",
        )
        db.add(ab_chapter)
        total_word_count += word_count
        chapter_count += 1

    base_cost_per_1000_words = 0.10
    estimated_cost = (
        (total_word_count / 1000.0) * base_cost_per_1000_words * cast("float", tier_config["cost_multiplier"])
    )
    if budget and estimated_cost > budget:
        logger.warning(
            "Estimated cost %.2f exceeds budget %.2f for project %s",
            estimated_cost,
            budget,
            project.id,
        )

    project.total_chapters = chapter_count
    project.estimated_cost = estimated_cost
    project.metadata_ = {
        **(project.metadata_ or {}),
        "estimated_word_count": total_word_count,
        "manuscript_id": str(manuscript_id),
    }

    await db.commit()
    await db.refresh(project)
    return project


# Stats


async def get_audiobook_stats(
    db: AsyncSession,
    org_id: uuid.UUID,
) -> dict:
    total_stmt = (
        select(func.count())
        .select_from(AudiobookProject)
        .where(
            AudiobookProject.org_id == org_id,
            AudiobookProject.deleted_at.is_(None),
        )
    )
    total_projects = (await db.execute(total_stmt)).scalar() or 0

    in_progress_statuses = ["configuring", "generating", "reviewing", "mastering"]
    in_progress_stmt = (
        select(func.count())
        .select_from(AudiobookProject)
        .where(
            AudiobookProject.org_id == org_id,
            AudiobookProject.status.in_(in_progress_statuses),
            AudiobookProject.deleted_at.is_(None),
        )
    )
    in_progress = (await db.execute(in_progress_stmt)).scalar() or 0

    completed_statuses = ["complete", "published"]
    completed_stmt = (
        select(func.count())
        .select_from(AudiobookProject)
        .where(
            AudiobookProject.org_id == org_id,
            AudiobookProject.status.in_(completed_statuses),
            AudiobookProject.deleted_at.is_(None),
        )
    )
    completed = (await db.execute(completed_stmt)).scalar() or 0

    duration_stmt = select(func.sum(AudiobookProject.total_duration_seconds)).where(
        AudiobookProject.org_id == org_id,
        AudiobookProject.deleted_at.is_(None),
    )
    total_duration = (await db.execute(duration_stmt)).scalar() or 0.0

    return {
        "total_projects": total_projects,
        "in_progress": in_progress,
        "completed": completed,
        "total_duration": float(total_duration),
    }


# Pause/Resume


async def pause_project(
    db: AsyncSession,
    project_id: uuid.UUID,
    org_id: uuid.UUID,
) -> dict | None:
    stmt = select(AudiobookProject).where(
        AudiobookProject.id == project_id,
        AudiobookProject.org_id == org_id,
        AudiobookProject.deleted_at.is_(None),
    )
    result = await db.execute(stmt)
    project = result.scalar_one_or_none()
    if not project:
        return None

    if project.status not in ["generating", "configuring", "reviewing"]:
        return {
            "project_id": project.id,
            "status": project.status,
            "message": f"Project is not in a pausable state (current status: {project.status})",
        }

    project.metadata_ = {
        **(project.metadata_ or {}),
        "paused_from_status": project.status,
    }
    project.status = "draft"
    await db.commit()

    return {
        "project_id": project.id,
        "status": project.status,
        "message": "Project generation paused successfully",
    }


async def resume_project(
    db: AsyncSession,
    project_id: uuid.UUID,
    org_id: uuid.UUID,
) -> dict | None:
    stmt = select(AudiobookProject).where(
        AudiobookProject.id == project_id,
        AudiobookProject.org_id == org_id,
        AudiobookProject.deleted_at.is_(None),
    )
    result = await db.execute(stmt)
    project = result.scalar_one_or_none()
    if not project:
        return None

    metadata = project.metadata_ or {}
    paused_from = metadata.get("paused_from_status")

    if not paused_from:
        return {
            "project_id": project.id,
            "status": project.status,
            "message": "Project was not paused or previous status not found",
        }

    project.status = paused_from
    metadata.pop("paused_from_status", None)
    project.metadata_ = metadata
    await db.commit()

    return {
        "project_id": project.id,
        "status": project.status,
        "message": "Project generation resumed successfully",
    }


# Cost estimate

# ACX's own guidance puts finished narration at about 9,300 words per hour.
NARRATION_WORDS_PER_MINUTE = 155


async def estimate_project_cost(
    db: AsyncSession,
    project_id: uuid.UUID,
    org_id: uuid.UUID,
) -> dict | None:
    """Estimate narration length and TTS cost from real project data.

    Length comes from the chapters' word counts at
    ``NARRATION_WORDS_PER_MINUTE``. Cost is the narrator voice's
    ``cost_per_minute`` times that length. When there is no narrator, or the
    voice carries no price, the cost is ``None`` and ``note`` says so: the
    estimate never invents a rate.
    """
    from app.modules.audiobook.service_voices import get_voice

    project = await get_project(db, project_id, org_id)
    if project is None:
        return None

    chapters = sorted(
        (ch for ch in project.chapters if ch.deleted_at is None),
        key=lambda ch: ch.chapter_number,
    )

    voice = None
    if project.narrator_voice_id:
        voice = await get_voice(db, project.narrator_voice_id, org_id)
    rate = float(voice.cost_per_minute) if voice is not None and voice.cost_per_minute is not None else None

    per_chapter = []
    total_words = 0
    for ch in chapters:
        words = int(ch.word_count or 0)
        minutes = round(words / NARRATION_WORDS_PER_MINUTE, 2)
        total_words += words
        per_chapter.append(
            {
                "chapter_id": ch.id,
                "chapter_number": ch.chapter_number,
                "word_count": words,
                "estimated_minutes": minutes,
                "cost_usd": round(minutes * rate, 2) if rate is not None else None,
            }
        )

    total_minutes = round(total_words / NARRATION_WORDS_PER_MINUTE, 2)

    note = None
    if not project.narrator_voice_id:
        note = "No narrator voice is selected, so no cost can be estimated."
    elif voice is None:
        note = "The narrator voice is no longer available, so no cost can be estimated."
    elif rate is None:
        note = f"The voice '{voice.name}' has no per-minute price on record, so no cost can be estimated."

    return {
        "project_id": project.id,
        "total_word_count": total_words,
        "words_per_minute": NARRATION_WORDS_PER_MINUTE,
        "estimated_duration_minutes": total_minutes,
        "voice_id": voice.id if voice is not None else None,
        "voice_name": voice.name if voice is not None else None,
        "provider": voice.provider if voice is not None else None,
        "cost_per_minute": rate,
        "total_cost_usd": round(total_minutes * rate, 2) if rate is not None else None,
        "per_chapter": per_chapter,
        "note": note,
    }
