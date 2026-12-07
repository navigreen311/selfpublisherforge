"""Business logic for the AI Writing Studio.

Handles manuscript CRUD, chapter management, version history, outline
generation, writing session tracking, auto-save, and readability analysis.

Uses the canonical ORM models from app.models.content rather than
defining module-local duplicates, to avoid table-definition conflicts
during integration.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import uuid as _uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import emit_event
from app.core.exceptions import AppException, NotFoundError
from app.models.content import (
    Chapter,
    ChapterVersion,
    ContentType,
    Manuscript,
    ManuscriptStatus,
    WritingSession,
)
from app.modules.ai_writing.readability import (
    analyze_readability,
    compute_readability,
)
from app.modules.ai_writing.schemas import (
    ChapterContent,
    ChapterCreate,
    ChapterOutline,
    ChapterReorderRequest,
    ChapterUpdate,
    ManuscriptAnalysis,
    ManuscriptResponse,
    OutlineChapter,
    OutlineGenerateRequest,
    OutlineGenerateResponse,
    OutlineRequest,
    OutlineResponse,
    ReadabilityScore,
    WritingSessionCreate,
    WritingSessionRecord,
)
from app.modules.ai_writing.tiptap_converter import strip_tags, tiptap_to_html, tiptap_to_text

logger = logging.getLogger(__name__)

WORD_COUNT_MULTIPLIER = float(os.environ.get("AI_WORD_COUNT_MULTIPLIER", "0.5"))

# Auto-save versioning thresholds
_VERSION_TIME_THRESHOLD = timedelta(minutes=5)
_VERSION_WORD_CHANGE_THRESHOLD = 100

# ---------------------------------------------------------------------------
# Canonical ORM models -- imported from the shared models registry so that
# SQLAlchemy sees a single table definition for each table name.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Manuscript helpers
# ---------------------------------------------------------------------------


async def _get_or_create_manuscript(db: AsyncSession, book_id: _uuid.UUID) -> Manuscript:
    """Return existing manuscript or create a new one for the given book."""
    # A book can carry more than one manuscript row (duplicate_manuscript makes
    # a second one), and a soft-deleted one must not be revived, so take the
    # oldest live row rather than scalar_one_or_none(), which raised on two.
    result = await db.execute(
        select(Manuscript)
        .where(Manuscript.book_id == book_id, Manuscript.deleted_at.is_(None))
        .order_by(Manuscript.created_at)
        .limit(1)
    )
    manuscript = result.scalar_one_or_none()
    if not manuscript:
        manuscript = Manuscript(
            id=_uuid.uuid4(),
            book_id=book_id,
            content_type=ContentType.FICTION,
            status=ManuscriptStatus.DRAFT,
        )
        db.add(manuscript)
        await db.flush()
    return manuscript


async def _require_manuscript(db: AsyncSession, manuscript_id: _uuid.UUID) -> Manuscript:
    """Load a manuscript by ID or raise 404."""
    result = await db.execute(
        select(Manuscript).where(
            Manuscript.id == manuscript_id,
            Manuscript.deleted_at.is_(None),
        )
    )
    manuscript = result.scalar_one_or_none()
    if not manuscript:
        raise NotFoundError("Manuscript", f"Manuscript {manuscript_id} not found")
    return manuscript


async def _require_chapter(db: AsyncSession, chapter_id: _uuid.UUID) -> Chapter:
    """Load a chapter by ID or raise 404."""
    result = await db.execute(
        select(Chapter).where(
            Chapter.id == chapter_id,
            Chapter.deleted_at.is_(None),
        )
    )
    chapter = result.scalar_one_or_none()
    if not chapter:
        raise NotFoundError("Chapter", f"Chapter {chapter_id} not found")
    return chapter


# ---------------------------------------------------------------------------
# Manuscript CRUD (enhanced)
# ---------------------------------------------------------------------------


async def list_manuscripts(
    db: AsyncSession,
    org_id: _uuid.UUID,
    status: str | None = None,
    sort: str = "recent",
    search: str | None = None,
) -> list[dict]:
    """List manuscripts for an organization with optional filters.

    Args:
        db: Async database session.
        org_id: Organization ID (tenant scope).
        status: Optional manuscript status filter (draft, revision, final, archived).
        sort: Sort order - 'recent' (default), 'oldest', 'title', 'word_count'.
        search: Optional search term for manuscript/book title.

    Returns:
        List of manuscript dicts with chapter metadata.
    """
    from app.models.project import Book

    stmt = (
        select(Manuscript, Book.title.label("book_title"))
        .join(Book, Manuscript.book_id == Book.id)
        .where(Manuscript.deleted_at.is_(None))
    )

    # Filter by org: books belong to projects which belong to orgs
    from app.models.project import Project

    stmt = stmt.join(Project, Book.project_id == Project.id).where(Project.org_id == org_id)

    if status:
        try:
            ms_status = ManuscriptStatus(status)
            stmt = stmt.where(Manuscript.status == ms_status)
        except ValueError:
            pass  # ignore invalid status

    if search:
        search_pattern = f"%{search}%"
        stmt = stmt.where(
            or_(
                Book.title.ilike(search_pattern),
                Manuscript.content.ilike(search_pattern),
            )
        )

    if sort == "oldest":
        stmt = stmt.order_by(Manuscript.created_at.asc())
    elif sort == "title":
        stmt = stmt.order_by(Book.title.asc())
    elif sort == "word_count":
        stmt = stmt.order_by(Manuscript.word_count.desc())
    else:  # 'recent' (default)
        stmt = stmt.order_by(Manuscript.updated_at.desc())

    result = await db.execute(stmt)
    rows = result.all()

    manuscripts = []
    for manuscript, book_title in rows:
        # Get chapter count
        ch_count_result = await db.execute(
            select(func.count(Chapter.id)).where(
                Chapter.manuscript_id == manuscript.id,
                Chapter.deleted_at.is_(None),
            )
        )
        chapter_count = ch_count_result.scalar() or 0

        manuscripts.append(
            {
                "id": manuscript.id,
                "book_id": manuscript.book_id,
                "title": book_title or "",
                "status": manuscript.status.value if manuscript.status else "draft",
                "content_type": manuscript.content_type.value if manuscript.content_type else "fiction",
                "word_count": manuscript.word_count,
                "chapter_count": chapter_count,
                "created_at": manuscript.created_at,
                "updated_at": manuscript.updated_at,
            }
        )

    return manuscripts


async def create_manuscript(
    db: AsyncSession,
    org_id: _uuid.UUID,
    user_id: _uuid.UUID,
    data: dict,
) -> dict:
    """Create a new manuscript with an optional initial chapter.

    Args:
        db: Async database session.
        org_id: Organization ID (for authorization context).
        user_id: Creating user's ID.
        data: Dict with keys: book_id, content_type (optional), title (optional).

    Returns:
        Dict with manuscript details and initial chapter.
    """
    book_id = data.get("book_id")
    if not book_id:
        raise AppException(
            status_code=422,
            code="VALIDATION_ERROR",
            message="book_id is required",
        )

    content_type_str = data.get("content_type", "fiction")
    try:
        content_type = ContentType(content_type_str)
    except ValueError:
        content_type = ContentType.FICTION

    manuscript = Manuscript(
        id=_uuid.uuid4(),
        book_id=_uuid.UUID(str(book_id)) if not isinstance(book_id, _uuid.UUID) else book_id,
        content_type=content_type,
        status=ManuscriptStatus.DRAFT,
        word_count=0,
    )
    db.add(manuscript)
    await db.flush()

    # Create initial chapter
    initial_title = data.get("initial_chapter_title", "Chapter 1")
    chapter = Chapter(
        id=_uuid.uuid4(),
        manuscript_id=manuscript.id,
        title=initial_title,
        content="",
        order_index=1,
        word_count=0,
    )
    db.add(chapter)
    await db.flush()
    await db.refresh(manuscript)
    await db.refresh(chapter)

    return {
        "id": manuscript.id,
        "book_id": manuscript.book_id,
        "status": manuscript.status.value,
        "content_type": manuscript.content_type.value,
        "word_count": 0,
        "created_at": manuscript.created_at,
        "updated_at": manuscript.updated_at,
        "chapters": [
            {
                "id": chapter.id,
                "title": chapter.title,
                "order": chapter.order_index,
                "word_count": 0,
            }
        ],
    }


async def get_manuscript(db: AsyncSession, book_id: _uuid.UUID) -> ManuscriptResponse:
    """Fetch the full manuscript with all chapters."""
    manuscript = await _get_or_create_manuscript(db, book_id)
    result = await db.execute(
        select(Chapter)
        .where(
            Chapter.manuscript_id == manuscript.id,
            Chapter.deleted_at.is_(None),
        )
        .order_by(Chapter.order_index)
    )
    chapters = result.scalars().all()

    chapter_items = [_chapter_to_schema(ch, book_id) for ch in chapters]
    total_words = sum(ch.word_count for ch in chapters)

    from app.models.project import Book, Project

    row = (
        await db.execute(
            select(Book.title, Book.metadata_, Project.target_word_count)
            .join(Project, Book.project_id == Project.id)
            .where(Book.id == book_id)
        )
    ).first()
    title = row[0] if row else ""
    target = _target_word_count(row[1], row[2]) if row else None
    return ManuscriptResponse(
        book_id=book_id,
        title=title,
        chapters=chapter_items,
        total_word_count=total_words,
        target_word_count=target,
    )


async def get_manuscript_by_id(db: AsyncSession, manuscript_id: _uuid.UUID) -> dict:
    """Fetch a manuscript by its ID with chapters metadata.

    Returns:
        Dict with manuscript details and chapters list.
    """
    manuscript = await _require_manuscript(db, manuscript_id)

    result = await db.execute(
        select(Chapter)
        .where(
            Chapter.manuscript_id == manuscript.id,
            Chapter.deleted_at.is_(None),
        )
        .order_by(Chapter.order_index)
    )
    chapters = result.scalars().all()
    total_words = sum(ch.word_count for ch in chapters)

    return {
        "id": manuscript.id,
        "book_id": manuscript.book_id,
        "status": manuscript.status.value if manuscript.status else "draft",
        "content_type": manuscript.content_type.value if manuscript.content_type else "fiction",
        "word_count": total_words,
        "created_at": manuscript.created_at,
        "updated_at": manuscript.updated_at,
        "chapters": [
            {
                "id": ch.id,
                "title": ch.title,
                "order": ch.order_index,
                "word_count": ch.word_count,
                "status": ch.status,
                "created_at": ch.created_at,
                "updated_at": ch.updated_at,
            }
            for ch in chapters
        ],
    }


async def update_manuscript(
    db: AsyncSession,
    manuscript_id: _uuid.UUID,
    data: dict,
) -> dict:
    """Partial update of manuscript metadata.

    Supported fields: status, content_type.
    """
    manuscript = await _require_manuscript(db, manuscript_id)

    if "status" in data:
        try:
            manuscript.status = ManuscriptStatus(data["status"])
        except ValueError:
            raise AppException(
                status_code=422,
                code="VALIDATION_ERROR",
                message=f"Invalid status: {data['status']}",
            ) from None

    if "content_type" in data:
        try:
            manuscript.content_type = ContentType(data["content_type"])
        except ValueError:
            raise AppException(
                status_code=422,
                code="VALIDATION_ERROR",
                message=f"Invalid content_type: {data['content_type']}",
            ) from None

    await db.flush()
    await db.refresh(manuscript)

    return {
        "id": manuscript.id,
        "book_id": manuscript.book_id,
        "status": manuscript.status.value,
        "content_type": manuscript.content_type.value,
        "word_count": manuscript.word_count,
        "updated_at": manuscript.updated_at,
    }


async def delete_manuscript(db: AsyncSession, manuscript_id: _uuid.UUID) -> dict:
    """Soft delete a manuscript by setting deleted_at."""
    manuscript = await _require_manuscript(db, manuscript_id)
    now = datetime.now(UTC)
    manuscript.deleted_at = now

    # Also soft-delete all chapters
    await db.execute(
        update(Chapter)
        .where(
            Chapter.manuscript_id == manuscript.id,
            Chapter.deleted_at.is_(None),
        )
        .values(deleted_at=now)
    )

    await db.flush()
    return {"id": manuscript.id, "deleted_at": now.isoformat()}


async def duplicate_manuscript(db: AsyncSession, manuscript_id: _uuid.UUID) -> dict:
    """Deep copy a manuscript with all its chapters.

    Creates a new manuscript linked to the same book, copies all
    non-deleted chapters with their content and order.
    """
    source = await _require_manuscript(db, manuscript_id)

    new_manuscript = Manuscript(
        id=_uuid.uuid4(),
        book_id=source.book_id,
        content_type=source.content_type,
        status=ManuscriptStatus.DRAFT,
        word_count=source.word_count,
    )
    db.add(new_manuscript)
    await db.flush()

    # Copy chapters
    result = await db.execute(
        select(Chapter)
        .where(
            Chapter.manuscript_id == source.id,
            Chapter.deleted_at.is_(None),
        )
        .order_by(Chapter.order_index)
    )
    source_chapters = result.scalars().all()

    new_chapters = []
    for ch in source_chapters:
        new_ch = Chapter(
            id=_uuid.uuid4(),
            manuscript_id=new_manuscript.id,
            title=ch.title,
            content=ch.content,
            order_index=ch.order_index,
            word_count=ch.word_count,
            status=ch.status,
        )
        db.add(new_ch)
        new_chapters.append(new_ch)

    await db.flush()
    await db.refresh(new_manuscript)

    return {
        "id": new_manuscript.id,
        "book_id": new_manuscript.book_id,
        "status": new_manuscript.status.value,
        "source_manuscript_id": source.id,
        "chapter_count": len(new_chapters),
        "created_at": new_manuscript.created_at,
    }


async def archive_manuscript(db: AsyncSession, manuscript_id: _uuid.UUID) -> dict:
    """Set a manuscript's status to 'archived'."""
    manuscript = await _require_manuscript(db, manuscript_id)
    manuscript.status = ManuscriptStatus.ARCHIVED
    await db.flush()
    await db.refresh(manuscript)

    return {
        "id": manuscript.id,
        "status": manuscript.status.value,
        "updated_at": manuscript.updated_at,
    }


# ---------------------------------------------------------------------------
# Manuscript / chapter CRUD (existing)
# ---------------------------------------------------------------------------


def _content_to_str(content: dict | str | None) -> str:
    """Chapter content is JSONB: the editor stores an HTML string, older rows a
    TipTap document. The API always returns a string."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return tiptap_to_html(content)
    return str(content)


def count_words(content: dict | str | None) -> int:
    """Count words in chapter content, ignoring HTML markup.

    The editor saves TipTap HTML, and ``len(content.split())`` counted
    ``<p>Hello</p>`` as one word and ``<p class="x">`` as two.
    """
    if not content:
        return 0
    if isinstance(content, dict):
        return len(tiptap_to_text(content).split())
    # Replace each tag with a space so adjacent blocks do not fuse into one word.
    return len(strip_tags(str(content), " ").split())


def _chapter_to_schema(ch: Chapter, book_id: _uuid.UUID) -> ChapterContent:
    """Map a canonical Chapter ORM instance to the API schema."""
    return ChapterContent(
        id=ch.id,
        book_id=book_id,
        title=ch.title,
        content=_content_to_str(ch.content),
        order=ch.order_index,
        synopsis="",
        word_count=ch.word_count,
        status=ch.status,
        target_word_count=ch.target_word_count,
        created_at=ch.created_at,
        updated_at=ch.updated_at,
    )


async def list_chapters(db: AsyncSession, book_id: _uuid.UUID) -> list[ChapterContent]:
    """List all chapters for a book, ordered."""
    manuscript = await _get_or_create_manuscript(db, book_id)
    result = await db.execute(
        select(Chapter)
        .where(
            Chapter.manuscript_id == manuscript.id,
            Chapter.deleted_at.is_(None),
        )
        .order_by(Chapter.order_index)
    )
    chapters = result.scalars().all()
    return [_chapter_to_schema(ch, book_id) for ch in chapters]


async def get_chapter(db: AsyncSession, book_id: _uuid.UUID, chapter_id: _uuid.UUID) -> ChapterContent:
    """Fetch a single chapter."""
    manuscript = await _get_or_create_manuscript(db, book_id)
    result = await db.execute(
        select(Chapter).where(
            Chapter.manuscript_id == manuscript.id,
            Chapter.id == chapter_id,
            Chapter.deleted_at.is_(None),
        )
    )
    ch = result.scalar_one_or_none()
    if not ch:
        raise AppException(
            status_code=404,
            code="CHAPTER_NOT_FOUND",
            message=f"Chapter {chapter_id} not found for book {book_id}",
        )
    return _chapter_to_schema(ch, book_id)


async def create_chapter(
    db: AsyncSession, book_id: _uuid.UUID, data: ChapterCreate, *, org_id: _uuid.UUID | None = None
) -> ChapterContent:
    """Create a new chapter for a book.

    With ``org_id`` (the router always passes it) a ``chapter.saved`` webhook
    event is recorded in the same transaction.
    """
    manuscript = await _get_or_create_manuscript(db, book_id)
    word_count = count_words(data.content)

    chapter = Chapter(
        id=_uuid.uuid4(),
        manuscript_id=manuscript.id,
        title=data.title,
        content=data.content or "",
        order_index=data.order,
        word_count=word_count,
    )
    db.add(chapter)
    await db.flush()
    await db.refresh(chapter)

    saved = _chapter_to_schema(chapter, book_id)
    if org_id is not None:
        await emit_chapter_saved(db, org_id, saved, created=True)
    return saved


async def update_chapter(
    db: AsyncSession,
    book_id: _uuid.UUID,
    chapter_id: _uuid.UUID,
    data: ChapterUpdate,
    user_id: _uuid.UUID | None = None,
    *,
    org_id: _uuid.UUID | None = None,
) -> ChapterContent:
    """Update an existing chapter.

    With ``org_id`` (the router always passes it) a ``chapter.saved`` webhook
    event is recorded in the same transaction.
    """
    manuscript = await _get_or_create_manuscript(db, book_id)
    result = await db.execute(
        select(Chapter).where(
            Chapter.manuscript_id == manuscript.id,
            Chapter.id == chapter_id,
            Chapter.deleted_at.is_(None),
        )
    )
    chapter = result.scalar_one_or_none()
    if not chapter:
        raise AppException(
            status_code=404,
            code="CHAPTER_NOT_FOUND",
            message=f"Chapter {chapter_id} not found for book {book_id}",
        )

    update_data = data.model_dump(exclude_unset=True)
    if "content" in update_data:
        new_content = update_data["content"] or ""
        update_data["content"] = new_content
        update_data["word_count"] = count_words(new_content)
        # Keep version history: snapshot what is about to be overwritten, on
        # the same cadence as save_chapter_content. Without this nothing ever
        # wrote a ChapterVersion, so the version list was always empty.
        if chapter.content and new_content != chapter.content:
            if await _should_snapshot(db, chapter.id, update_data["word_count"]):
                db.add(
                    ChapterVersion(
                        id=_uuid.uuid4(),
                        chapter_id=chapter.id,
                        content=chapter.content,
                        word_count=chapter.word_count,
                        created_by=user_id,
                    )
                )

    # Map schema field names to canonical ORM column names
    field_map = {"order": "order_index", "synopsis": None}
    for field, value in update_data.items():
        orm_field = field_map.get(field, field)
        if orm_field is not None:
            setattr(chapter, orm_field, value)

    await db.flush()
    await db.refresh(chapter)

    saved = _chapter_to_schema(chapter, book_id)
    if org_id is not None:
        await emit_chapter_saved(db, org_id, saved, created=False)
    return saved


async def reorder_chapters(
    db: AsyncSession, book_id: _uuid.UUID, reorder: ChapterReorderRequest
) -> list[ChapterContent]:
    """Reorder chapters based on the provided order mapping."""
    manuscript = await _get_or_create_manuscript(db, book_id)
    for item in reorder.chapters:
        await db.execute(
            update(Chapter)
            .where(
                Chapter.manuscript_id == manuscript.id,
                Chapter.id == item.chapter_id,
            )
            .values(order_index=item.order)
        )
    await db.flush()
    return await list_chapters(db, book_id)


# ---------------------------------------------------------------------------
# Chapter Version History
# ---------------------------------------------------------------------------


async def create_version_snapshot(
    db: AsyncSession,
    chapter_id: _uuid.UUID,
    content: dict | str | None,
    word_count: int,
    user_id: _uuid.UUID | None = None,
) -> dict:
    """Create a version snapshot of a chapter's content.

    Args:
        db: Async database session.
        chapter_id: Chapter to snapshot.
        content: Content at time of snapshot.
        word_count: Word count at time of snapshot.
        user_id: Optional user who triggered the snapshot.

    Returns:
        Dict with version details.
    """
    # Verify chapter exists
    await _require_chapter(db, chapter_id)

    version = ChapterVersion(
        id=_uuid.uuid4(),
        chapter_id=chapter_id,
        content=content,
        word_count=word_count,
        # The column is created_by; ``snapshot_by`` is not a mapped attribute,
        # so every snapshot raised TypeError before it was ever written.
        created_by=user_id,
    )
    db.add(version)
    await db.flush()
    await db.refresh(version)

    return {
        "id": version.id,
        "chapter_id": version.chapter_id,
        "word_count": version.word_count,
        "snapshot_by": version.created_by,
        "created_at": version.created_at,
    }


async def list_versions(db: AsyncSession, chapter_id: _uuid.UUID) -> list[dict]:
    """List version snapshots for a chapter, newest first, limit 50.

    Returns:
        List of version dicts (without full content for performance).
    """
    result = await db.execute(
        select(ChapterVersion)
        .where(
            ChapterVersion.chapter_id == chapter_id,
            ChapterVersion.deleted_at.is_(None),
        )
        .order_by(ChapterVersion.created_at.desc())
        .limit(50)
    )
    versions = result.scalars().all()

    return [
        {
            "id": v.id,
            "chapter_id": v.chapter_id,
            "word_count": v.word_count,
            "snapshot_by": v.created_by,
            "created_at": v.created_at,
        }
        for v in versions
    ]


async def get_version(db: AsyncSession, version_id: _uuid.UUID) -> dict:
    """Get a full version snapshot including content.

    Returns:
        Dict with version details and content.

    Raises:
        NotFoundError: If version not found.
    """
    result = await db.execute(
        select(ChapterVersion).where(
            ChapterVersion.id == version_id,
            ChapterVersion.deleted_at.is_(None),
        )
    )
    version = result.scalar_one_or_none()
    if not version:
        raise NotFoundError("ChapterVersion", f"Version {version_id} not found")

    return {
        "id": version.id,
        "chapter_id": version.chapter_id,
        "content": version.content,
        "word_count": version.word_count,
        "snapshot_by": version.created_by,
        "created_at": version.created_at,
    }


async def restore_version(
    db: AsyncSession,
    chapter_id: _uuid.UUID,
    version_id: _uuid.UUID,
) -> dict:
    """Restore a chapter to a previous version.

    Workflow:
        1. Snapshot current content as a new version (so nothing is lost).
        2. Replace chapter content with the target version's content.

    Returns:
        Dict with restored chapter details and new version ID.
    """
    chapter = await _require_chapter(db, chapter_id)

    # Load the target version
    result = await db.execute(
        select(ChapterVersion).where(
            ChapterVersion.id == version_id,
            ChapterVersion.chapter_id == chapter_id,
            ChapterVersion.deleted_at.is_(None),
        )
    )
    target_version = result.scalar_one_or_none()
    if not target_version:
        raise NotFoundError(
            "ChapterVersion",
            f"Version {version_id} not found for chapter {chapter_id}",
        )

    # Snapshot current content before overwriting
    current_snapshot = ChapterVersion(
        id=_uuid.uuid4(),
        chapter_id=chapter_id,
        content=chapter.content,
        word_count=chapter.word_count,
    )
    db.add(current_snapshot)

    # Restore content from target version
    chapter.content = target_version.content
    chapter.word_count = target_version.word_count

    await db.flush()
    await db.refresh(chapter)
    await db.refresh(current_snapshot)

    return {
        "chapter_id": chapter.id,
        "restored_from_version_id": version_id,
        "backup_version_id": current_snapshot.id,
        "word_count": chapter.word_count,
        "updated_at": chapter.updated_at,
    }


async def prune_old_versions(
    db: AsyncSession,
    chapter_id: _uuid.UUID,
    keep: int = 50,
) -> dict:
    """Remove oldest version snapshots beyond the keep limit.

    Args:
        db: Async database session.
        chapter_id: Chapter whose versions to prune.
        keep: Number of most recent versions to keep.

    Returns:
        Dict with pruned count.
    """
    # Find IDs to keep (most recent N)
    keep_subq = (
        select(ChapterVersion.id)
        .where(
            ChapterVersion.chapter_id == chapter_id,
            ChapterVersion.deleted_at.is_(None),
        )
        .order_by(ChapterVersion.created_at.desc())
        .limit(keep)
        .subquery()
    )

    # Count versions to prune
    count_result = await db.execute(
        select(func.count(ChapterVersion.id)).where(
            ChapterVersion.chapter_id == chapter_id,
            ChapterVersion.deleted_at.is_(None),
            ChapterVersion.id.not_in(select(keep_subq.c.id)),
        )
    )
    prune_count = count_result.scalar() or 0

    if prune_count > 0:
        # Soft-delete old versions
        now = datetime.now(UTC)
        await db.execute(
            update(ChapterVersion)
            .where(
                ChapterVersion.chapter_id == chapter_id,
                ChapterVersion.deleted_at.is_(None),
                ChapterVersion.id.not_in(select(keep_subq.c.id)),
            )
            .values(deleted_at=now)
        )
        await db.flush()

    return {"chapter_id": chapter_id, "pruned": prune_count, "kept": keep}


# ---------------------------------------------------------------------------
# Auto-save with versioning
# ---------------------------------------------------------------------------


async def save_chapter_content(
    db: AsyncSession,
    chapter_id: _uuid.UUID,
    content: dict | str,
    word_count: int,
    user_id: _uuid.UUID | None = None,
) -> dict:
    """Save chapter content with intelligent auto-versioning.

    Creates a version snapshot if:
      - More than 5 minutes since last version, OR
      - Word count changed by more than 100 words since last version.

    Args:
        db: Async database session.
        chapter_id: Chapter to save.
        content: New content.
        word_count: New word count.
        user_id: User performing the save.

    Returns:
        Dict with save details and optional version info.
    """
    chapter = await _require_chapter(db, chapter_id)

    # Check if we should create a version snapshot
    should_snapshot = False
    now = datetime.now(UTC)

    # Find the most recent version
    last_version_result = await db.execute(
        select(ChapterVersion)
        .where(
            ChapterVersion.chapter_id == chapter_id,
            ChapterVersion.deleted_at.is_(None),
        )
        .order_by(ChapterVersion.created_at.desc())
        .limit(1)
    )
    last_version = last_version_result.scalar_one_or_none()

    if last_version is None:
        # No versions yet -- always snapshot
        should_snapshot = True
    else:
        time_since_last = (
            now - last_version.created_at.replace(tzinfo=UTC)
            if last_version.created_at.tzinfo is None
            else now - last_version.created_at
        )
        word_delta = abs(word_count - (last_version.word_count or 0))

        if time_since_last >= _VERSION_TIME_THRESHOLD or word_delta >= _VERSION_WORD_CHANGE_THRESHOLD:
            should_snapshot = True

    version_id = None
    if should_snapshot:
        # Snapshot the CURRENT content before replacing
        snapshot = await create_version_snapshot(db, chapter_id, chapter.content, chapter.word_count, user_id)
        version_id = snapshot["id"]

    # Update chapter content
    chapter.content = content
    chapter.word_count = word_count

    await db.flush()
    await db.refresh(chapter)

    return {
        "chapter_id": chapter.id,
        "word_count": chapter.word_count,
        "updated_at": chapter.updated_at,
        "version_created": version_id is not None,
        "version_id": version_id,
    }


# ---------------------------------------------------------------------------
# Writing Sessions (enhanced)
# ---------------------------------------------------------------------------


async def start_session(
    db: AsyncSession,
    user_id: _uuid.UUID,
    org_id: _uuid.UUID,
    manuscript_id: _uuid.UUID,
    chapter_id: _uuid.UUID | None = None,
) -> dict:
    """Start a new writing session.

    Args:
        db: Async database session.
        user_id: User starting the session.
        org_id: Organization ID.
        manuscript_id: Manuscript being worked on.
        chapter_id: Optional specific chapter.

    Returns:
        Dict with session details.
    """
    # Resolve book_id from manuscript
    manuscript = await _require_manuscript(db, manuscript_id)

    session = WritingSession(
        id=_uuid.uuid4(),
        user_id=user_id,
        book_id=manuscript.book_id,
        chapter_id=chapter_id,
        words_written=0,
        duration_seconds=0,
    )
    db.add(session)
    await db.flush()
    await db.refresh(session)

    return {
        "id": session.id,
        "user_id": session.user_id,
        "book_id": session.book_id,
        "manuscript_id": manuscript_id,
        "chapter_id": session.chapter_id,
        "words_written": session.words_written,
        "started_at": session.created_at,
    }


async def heartbeat_session(
    db: AsyncSession,
    session_id: _uuid.UUID,
    words_written: int,
) -> dict:
    """Update a writing session's word count (heartbeat).

    Called periodically by the frontend to track progress.

    Args:
        db: Async database session.
        session_id: Session to update.
        words_written: Total words written so far in this session.

    Returns:
        Dict with updated session details.
    """
    result = await db.execute(select(WritingSession).where(WritingSession.id == session_id))
    session = result.scalar_one_or_none()
    if not session:
        raise NotFoundError("WritingSession", f"Session {session_id} not found")

    session.words_written = words_written
    await db.flush()
    await db.refresh(session)

    return {
        "id": session.id,
        "words_written": session.words_written,
        "updated_at": session.updated_at,
    }


async def end_session(
    db: AsyncSession,
    session_id: _uuid.UUID,
    words_written: int,
    duration: int,
) -> dict:
    """End a writing session, recording final word count and duration.

    Args:
        db: Async database session.
        session_id: Session to end.
        words_written: Final words written count.
        duration: Duration in seconds.

    Returns:
        Dict with completed session details.
    """
    result = await db.execute(select(WritingSession).where(WritingSession.id == session_id))
    session = result.scalar_one_or_none()
    if not session:
        raise NotFoundError("WritingSession", f"Session {session_id} not found")

    session.words_written = words_written
    session.duration_seconds = duration
    await db.flush()
    await db.refresh(session)

    return {
        "id": session.id,
        "user_id": session.user_id,
        "book_id": session.book_id,
        "chapter_id": session.chapter_id,
        "words_written": session.words_written,
        "duration_seconds": session.duration_seconds,
        "duration_minutes": session.duration_seconds // 60,
        "started_at": session.created_at,
        "ended_at": session.updated_at,
    }


async def list_sessions(
    db: AsyncSession,
    manuscript_id: _uuid.UUID | None = None,
    user_id: _uuid.UUID | None = None,
    limit: int = 20,
) -> list[dict]:
    """List writing sessions with optional filters.

    Includes book title and chapter title for display purposes.

    Args:
        db: Async database session.
        manuscript_id: Optional filter by manuscript (via book_id).
        user_id: Optional filter by user.
        limit: Maximum number of sessions to return.

    Returns:
        List of session dicts with book/chapter titles.
    """
    from app.models.project import Book

    stmt = select(
        WritingSession,
        Book.title.label("book_title"),
    ).join(Book, WritingSession.book_id == Book.id)

    if manuscript_id:
        # Resolve book_id from manuscript
        ms_result = await db.execute(select(Manuscript.book_id).where(Manuscript.id == manuscript_id))
        book_id = ms_result.scalar_one_or_none()
        if book_id:
            stmt = stmt.where(WritingSession.book_id == book_id)

    if user_id:
        stmt = stmt.where(WritingSession.user_id == user_id)

    stmt = stmt.order_by(WritingSession.created_at.desc()).limit(limit)

    result = await db.execute(stmt)
    rows = result.all()

    sessions = []
    for session, book_title in rows:
        # Resolve chapter title if applicable
        chapter_title = None
        if session.chapter_id:
            ch_result = await db.execute(select(Chapter.title).where(Chapter.id == session.chapter_id))
            chapter_title = ch_result.scalar_one_or_none()

        sessions.append(
            {
                "id": session.id,
                "user_id": session.user_id,
                "book_id": session.book_id,
                "book_title": book_title or "",
                "chapter_id": session.chapter_id,
                "chapter_title": chapter_title,
                "words_written": session.words_written,
                "duration_seconds": session.duration_seconds,
                "duration_minutes": session.duration_seconds // 60,
                "started_at": session.created_at,
            }
        )

    return sessions


async def record_writing_session(
    db: AsyncSession,
    user_id: _uuid.UUID,
    data: WritingSessionCreate,
    org_id: _uuid.UUID | None = None,
) -> WritingSessionRecord:
    """Record a writing session.

    The canonical WritingSession model stores duration in seconds, so we
    convert from the API's minutes representation.

    ``org_id`` is required by the WritingSession table; it was neither a
    parameter here nor passed by the route, so every recorded session violated
    the NOT NULL constraint.
    """
    # writing_sessions.manuscript_id is NOT NULL, but the request only carries
    # a book_id, so resolve the book's manuscript rather than failing on the
    # constraint.
    manuscript_id = await db.scalar(select(Manuscript.id).where(Manuscript.book_id == data.book_id).limit(1))
    if manuscript_id is None:
        raise AppException(
            status_code=422,
            code="NO_MANUSCRIPT_FOR_BOOK",
            message="Cannot record a writing session for a book that has no manuscript yet.",
        )

    session = WritingSession(
        id=_uuid.uuid4(),
        org_id=org_id,
        user_id=user_id,
        manuscript_id=manuscript_id,
        book_id=data.book_id,
        chapter_id=data.chapter_id,
        words_written=data.words_written,
        duration_seconds=data.duration_minutes * 60,
    )
    db.add(session)
    await db.flush()
    await db.refresh(session)

    return WritingSessionRecord(
        id=session.id,
        user_id=session.user_id,
        book_id=session.book_id,
        words_written=session.words_written,
        duration_minutes=session.duration_seconds // 60,
        chapter_id=session.chapter_id,
        notes=data.notes,
        created_at=session.created_at,
    )


# ---------------------------------------------------------------------------
# Readability / analysis (enhanced)
# ---------------------------------------------------------------------------


async def get_readability_score(db: AsyncSession, book_id: _uuid.UUID) -> ReadabilityScore:
    """Compute readability metrics for the full manuscript."""
    manuscript = await _get_or_create_manuscript(db, book_id)
    result = await db.execute(
        select(Chapter.content)
        .where(
            Chapter.manuscript_id == manuscript.id,
            Chapter.deleted_at.is_(None),
        )
        .order_by(Chapter.order_index)
    )
    contents = result.scalars().all()
    full_text = "\n\n".join(c for c in contents if c)
    metrics = analyze_readability(full_text)

    return ReadabilityScore(
        flesch_kincaid_grade=metrics.flesch_kincaid_grade,
        flesch_reading_ease=metrics.flesch_reading_ease,
        gunning_fog=metrics.gunning_fog,
        smog_index=metrics.smog_index,
        word_count=metrics.word_count,
        sentence_count=metrics.sentence_count,
        syllable_count=metrics.syllable_count,
        avg_words_per_sentence=metrics.avg_words_per_sentence,
        avg_syllables_per_word=metrics.avg_syllables_per_word,
        reading_level=metrics.reading_level,
    )


async def get_computed_readability(text: str) -> dict:
    """Compute enhanced readability metrics for the Writing Studio.

    Returns dict with: grade_level, flesch_ease, flesch_label,
    passive_voice_pct, avg_sentence_length, word_count, suggestions[].
    """
    result = compute_readability(text)
    return {
        "grade_level": result.grade_level,
        "flesch_ease": result.flesch_ease,
        "flesch_label": result.flesch_label,
        "passive_voice_pct": result.passive_voice_pct,
        "avg_sentence_length": result.avg_sentence_length,
        "word_count": result.word_count,
        "suggestions": list(result.suggestions),
    }


async def analyze_manuscript(db: AsyncSession, book_id: _uuid.UUID) -> ManuscriptAnalysis:
    """Full manuscript analysis including readability, pacing, word count."""
    readability = await get_readability_score(db, book_id)

    manuscript = await _get_or_create_manuscript(db, book_id)
    result = await db.execute(
        select(Chapter)
        .where(
            Chapter.manuscript_id == manuscript.id,
            Chapter.deleted_at.is_(None),
        )
        .order_by(Chapter.order_index)
    )
    chapters = result.scalars().all()
    chapter_count = len(chapters)
    word_counts = [ch.word_count for ch in chapters]
    total_words = sum(word_counts)
    avg_chapter_wc = round(total_words / chapter_count, 1) if chapter_count else 0.0

    # Simple pacing analysis
    pacing_notes: list[str] = []
    if chapter_count > 0:
        if avg_chapter_wc < 1500:
            pacing_notes.append("Chapters are short. Consider expanding key scenes.")
        elif avg_chapter_wc > 5000:
            pacing_notes.append("Chapters are long. Consider splitting for better pacing.")

        for ch in chapters:
            if ch.word_count > 0 and ch.word_count < avg_chapter_wc * WORD_COUNT_MULTIPLIER:
                pacing_notes.append(f"Chapter '{ch.title}' (#{ch.order_index}) is significantly shorter than average.")
            elif ch.word_count > avg_chapter_wc * 1.5:
                pacing_notes.append(f"Chapter '{ch.title}' (#{ch.order_index}) is significantly longer than average.")

    return ManuscriptAnalysis(
        book_id=book_id,
        readability=readability,
        total_word_count=total_words,
        chapter_count=chapter_count,
        avg_chapter_word_count=avg_chapter_wc,
        pacing_notes=pacing_notes,
    )


# ---------------------------------------------------------------------------
# Outline generation
# ---------------------------------------------------------------------------


async def generate_outline(
    db: AsyncSession,
    book_id: _uuid.UUID,
    request: OutlineRequest,
) -> OutlineResponse:
    """Generate a book outline using AI and optionally save chapters."""
    from app.modules.ai_writing.generator import _call_llm, resolve_model
    from app.modules.ai_writing.prompts import outline_prompt

    context = {
        "genre": request.genre,
        "premise": request.premise,
        "num_chapters": request.num_chapters,
        "tone": request.tone,
        "target_audience": request.target_audience,
        "additional_instructions": request.additional_instructions,
    }
    system_msg, user_msg = outline_prompt(context)
    messages = [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg},
    ]
    model = resolve_model("auto")
    raw = await _call_llm(messages, model)

    # Parse the JSON from the LLM response
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # Try to extract JSON from markdown code blocks
        import re

        json_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
        data = json.loads(json_match.group(1)) if json_match else {"chapters": [], "summary": raw}

    chapters = [
        OutlineChapter(
            title=ch.get("title", f"Chapter {i + 1}"),
            synopsis=ch.get("synopsis", ""),
            key_points=ch.get("key_points", []),
        )
        for i, ch in enumerate(data.get("chapters", []))
    ]

    return OutlineResponse(
        book_id=book_id,
        chapters=chapters,
        summary=data.get("summary", ""),
        generated_at=datetime.now(UTC),
    )


async def generate_outline_standalone(
    request: OutlineGenerateRequest,
    db: AsyncSession,
) -> OutlineGenerateResponse:
    """Generate a book outline using AI without requiring an existing book.

    Builds a structured system prompt for outline generation, calls the LLM
    following the same pattern as the book-bound outline endpoint, and parses
    the response into typed ChapterOutline objects.
    """
    from app.modules.ai_writing.generator import _call_llm, resolve_model

    # -- Build the system prompt ------------------------------------------------
    system_parts = [
        "You are an expert book outline architect. You create detailed, "
        "well-structured book outlines that serve as comprehensive blueprints "
        "for authors.",
        f"Genre: {request.genre}.",
        f"Tone: {request.tone}.",
    ]
    system_msg = " ".join(system_parts)

    # -- Build the user prompt --------------------------------------------------
    user_parts = [
        f'Generate a detailed outline for a book titled "{request.book_title}".',
        f"Genre: {request.genre}.",
        f"Number of chapters: {request.num_chapters}.",
    ]
    if request.premise:
        user_parts.append(f"Premise: {request.premise}")
    if request.target_audience:
        user_parts.append(f"Target audience: {request.target_audience}")

    user_parts.append(
        "\nFor each chapter provide:\n"
        "- chapter_number (integer)\n"
        "- title (string)\n"
        "- description (2-3 sentence summary)\n"
        "- key_points (list of 2-4 bullet points)\n"
        "- estimated_word_count (integer)\n\n"
        "Also include a 'synopsis' field with a 2-3 paragraph overall book synopsis.\n\n"
        "Return ONLY valid JSON with the structure:\n"
        '{"chapters": [{"chapter_number": 1, "title": "...", "description": "...", '
        '"key_points": ["..."], "estimated_word_count": 3000}], '
        '"synopsis": "overall book synopsis"}'
    )
    user_msg = "\n".join(user_parts)

    messages = [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg},
    ]
    model = resolve_model("auto")
    raw = await _call_llm(messages, model)

    # -- Parse the LLM JSON response -------------------------------------------
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        import re as _re

        json_match = _re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, _re.DOTALL)
        data = json.loads(json_match.group(1)) if json_match else {"chapters": [], "synopsis": raw}

    chapters = [
        ChapterOutline(
            chapter_number=ch.get("chapter_number", i + 1),
            title=ch.get("title", f"Chapter {i + 1}"),
            description=ch.get("description", ch.get("synopsis", "")),
            key_points=ch.get("key_points", []),
            estimated_word_count=ch.get("estimated_word_count", 3000),
        )
        for i, ch in enumerate(data.get("chapters", []))
    ]

    return OutlineGenerateResponse(
        book_title=request.book_title,
        genre=request.genre,
        total_chapters=len(chapters),
        chapters=chapters,
        synopsis=data.get("synopsis", ""),
    )


# ===========================================================================
# Writing Studio: org-scoped books, versions, sessions, analytics, export
# ===========================================================================
#
# Everything below takes the caller's org_id and refuses (404) a book that
# belongs to another organization. Books carry no org_id of their own; the
# tenant is the owning Project's org_id, so every lookup joins through it.


def _enum_value(value: object) -> str:
    return str(getattr(value, "value", value))


def _target_word_count(metadata: dict | None, project_target: int | None) -> int | None:
    raw = (metadata or {}).get("target_word_count")
    if isinstance(raw, int) and raw > 0:
        return raw
    return project_target


async def _should_snapshot(db: AsyncSession, chapter_id: _uuid.UUID, new_word_count: int) -> bool:
    """Snapshot when there is no version yet, the last one is >= 5 minutes old,
    or the word count moved by >= 100 since it."""
    last = (
        await db.execute(
            select(ChapterVersion)
            .where(ChapterVersion.chapter_id == chapter_id, ChapterVersion.deleted_at.is_(None))
            .order_by(ChapterVersion.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if last is None:
        return True
    created = last.created_at
    if created is None:
        return True
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    if datetime.now(UTC) - created >= _VERSION_TIME_THRESHOLD:
        return True
    return abs(new_word_count - (last.word_count or 0)) >= _VERSION_WORD_CHANGE_THRESHOLD


async def require_book(db: AsyncSession, org_id: _uuid.UUID, book_id: _uuid.UUID):
    """Return the live Book ``book_id`` if it belongs to ``org_id``, else 404.

    Another org's book and a missing book are indistinguishable on purpose.
    """
    from sqlalchemy.orm import noload

    from app.models.project import Book, Project

    book = (
        await db.execute(
            select(Book)
            .join(Project, Book.project_id == Project.id)
            .where(
                Book.id == book_id,
                Book.deleted_at.is_(None),
                Project.org_id == org_id,
                Project.deleted_at.is_(None),
            )
            .options(noload("*"))
        )
    ).scalar_one_or_none()
    if book is None:
        raise NotFoundError("Book", "Book not found")
    return book


async def resolve_book_ref(db: AsyncSession, org_id: _uuid.UUID, ref_id: _uuid.UUID):
    """Resolve a Writing Studio "manuscript id" to the org's Book.

    The frontend uses the book id everywhere it says manuscript id; a real
    Manuscript id is accepted too, so either works.
    """
    try:
        return await require_book(db, org_id, ref_id)
    except NotFoundError:
        pass
    book_id = await db.scalar(
        select(Manuscript.book_id).where(Manuscript.id == ref_id, Manuscript.deleted_at.is_(None))
    )
    if book_id is None:
        raise NotFoundError("Book", "Book not found")
    return await require_book(db, org_id, book_id)


async def _require_project(db: AsyncSession, org_id: _uuid.UUID, project_id: _uuid.UUID):
    from app.models.project import Project

    project = (
        await db.execute(
            select(Project).where(
                Project.id == project_id,
                Project.org_id == org_id,
                Project.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if project is None:
        raise NotFoundError("Project", "Project not found")
    return project


async def _book_entries(db: AsyncSession, org_id: _uuid.UUID, book_ids: list[_uuid.UUID] | None = None) -> list[dict]:
    """Build BookEntry dicts for the org's live books (optionally a subset)."""
    from app.models.project import Book, Project

    stmt = (
        select(Book, Project)
        .join(Project, Book.project_id == Project.id)
        .where(
            Book.deleted_at.is_(None),
            Project.org_id == org_id,
            Project.deleted_at.is_(None),
        )
        .order_by(Book.updated_at.desc(), Book.created_at.desc())
    )
    if book_ids is not None:
        stmt = stmt.where(Book.id.in_(book_ids))
    from sqlalchemy.orm import noload

    stmt = stmt.options(noload("*"))
    rows = (await db.execute(stmt)).all()
    if not rows:
        return []

    ids = [book.id for book, _ in rows]
    stats_rows = (
        await db.execute(
            select(
                Manuscript.book_id,
                func.count(Chapter.id),
                func.coalesce(func.sum(Chapter.word_count), 0),
            )
            .join(Chapter, Chapter.manuscript_id == Manuscript.id)
            .where(
                Manuscript.book_id.in_(ids),
                Manuscript.deleted_at.is_(None),
                Chapter.deleted_at.is_(None),
            )
            .group_by(Manuscript.book_id)
        )
    ).all()
    stats = {row[0]: (int(row[1] or 0), int(row[2] or 0)) for row in stats_rows}

    entries = []
    for book, project in rows:
        meta = dict(book.metadata_ or {})
        chapter_count, word_count = stats.get(book.id, (0, 0))
        entries.append(
            {
                "id": book.id,
                "title": book.title,
                "subtitle": book.subtitle,
                "status": _enum_value(book.status),
                "format": _enum_value(book.format) if book.format is not None else None,
                "project_id": book.project_id,
                "genre": project.genre,
                "description": project.description,
                "metadata": meta,
                "chapter_count": chapter_count,
                "word_count": word_count,
                "target_word_count": _target_word_count(meta, project.target_word_count),
                "cover_url": meta.get("cover_url") or project.cover_image_url,
                "created_at": book.created_at,
                "updated_at": book.updated_at,
            }
        )
    return entries


async def list_books(db: AsyncSession, org_id: _uuid.UUID) -> list[dict]:
    """All live books in the organization, most recently updated first."""
    return await _book_entries(db, org_id)


async def get_book_entry(db: AsyncSession, org_id: _uuid.UUID, book_id: _uuid.UUID) -> dict:
    entries = await _book_entries(db, org_id, [book_id])
    if not entries:
        raise NotFoundError("Book", "Book not found")
    return entries[0]


async def create_book(db: AsyncSession, org_id: _uuid.UUID, data) -> dict:
    """Create a Book (and its Manuscript) for the org.

    ``books.project_id`` is NOT NULL, so a book created without a project gets
    its own Project of type "book" -- what the /writing/new form describes.
    """
    from app.models.project import Book, BookFormat, BookStatus, Project, ProjectStatus, ProjectType

    book_id = _uuid.uuid4()
    if data.project_id is not None:
        project = await _require_project(db, org_id, data.project_id)
    else:
        project = Project(
            id=_uuid.uuid4(),
            org_id=org_id,
            title=data.title,
            description=data.description,
            type=ProjectType.BOOK,
            status=ProjectStatus.DRAFT,
            genre=data.genre,
            target_word_count=data.target_word_count or None,
        )
        # Tell projects this project exists only to hold this book, so it is
        # cleaned up with the book (see delete_book).
        from app.modules.projects.service import mark_auto_created

        mark_auto_created(project, book_id)
        db.add(project)
        await db.flush()

    metadata: dict = {}
    if data.type:
        metadata["type"] = data.type
    if data.target_word_count:
        metadata["target_word_count"] = data.target_word_count

    book = Book(
        id=book_id,
        project_id=project.id,
        title=data.title,
        subtitle=data.subtitle,
        format=BookFormat(data.format),
        status=BookStatus.DRAFT,
        metadata_=metadata or None,
    )
    db.add(book)
    await db.flush()

    db.add(
        Manuscript(
            id=_uuid.uuid4(),
            book_id=book.id,
            content_type=ContentType(data.content_type.value),
            status=ManuscriptStatus.DRAFT,
            word_count=0,
        )
    )
    await db.flush()
    # Webhook outbox (P-06): committed with the book, delivered by the worker.
    await emit_event(
        db,
        org_id,
        "book.created",
        {"book_id": book.id, "project_id": project.id, "title": book.title, "format": data.format},
    )
    return await get_book_entry(db, org_id, book.id)


async def update_book(db: AsyncSession, org_id: _uuid.UUID, book_id: _uuid.UUID, data) -> dict:
    """Partial update of a book; ``project_id`` moves it to another org project."""
    from app.models.project import BookStatus, Project

    book = await require_book(db, org_id, book_id)
    fields = data.model_dump(exclude_unset=True)

    if fields.get("title") is not None:
        book.title = fields["title"]
    if "subtitle" in fields:
        book.subtitle = fields["subtitle"]
    if fields.get("status") is not None:
        book.status = BookStatus(fields["status"])
    if fields.get("project_id") is not None:
        target = await _require_project(db, org_id, fields["project_id"])
        book.project_id = target.id
    if "target_word_count" in fields:
        meta = dict(book.metadata_ or {})
        if fields["target_word_count"]:
            meta["target_word_count"] = fields["target_word_count"]
        else:
            meta.pop("target_word_count", None)
        book.metadata_ = meta

    if "genre" in fields or "description" in fields:
        project = (await db.execute(select(Project).where(Project.id == book.project_id))).scalar_one()
        if "genre" in fields:
            project.genre = fields["genre"]
        if "description" in fields:
            project.description = fields["description"]

    book.updated_at = datetime.now(UTC)
    await db.flush()
    return await get_book_entry(db, org_id, book.id)


async def delete_book(db: AsyncSession, org_id: _uuid.UUID, book_id: _uuid.UUID) -> dict:
    """Soft-delete a book with its manuscripts and chapters."""
    book = await require_book(db, org_id, book_id)
    now = datetime.now(UTC)
    book.deleted_at = now
    manuscript_ids = select(Manuscript.id).where(Manuscript.book_id == book.id).scalar_subquery()
    await db.execute(
        update(Chapter)
        .where(Chapter.manuscript_id.in_(manuscript_ids), Chapter.deleted_at.is_(None))
        .values(deleted_at=now)
    )
    await db.execute(
        update(Manuscript).where(Manuscript.book_id == book.id, Manuscript.deleted_at.is_(None)).values(deleted_at=now)
    )
    await db.flush()
    # A project ai_writing created only for this book goes with it (projects
    # decides; a project the author made, or one with other live books, stays).
    from app.modules.projects.service import on_book_deleted

    await on_book_deleted(db, org_id, book.project_id)
    return {"id": book.id, "deleted_at": now.isoformat()}


async def delete_chapter(db: AsyncSession, book_id: _uuid.UUID, chapter_id: _uuid.UUID) -> dict:
    """Soft-delete one chapter of the book's manuscript (404 if not in it)."""
    manuscript = await _get_or_create_manuscript(db, book_id)
    chapter = (
        await db.execute(
            select(Chapter).where(
                Chapter.id == chapter_id,
                Chapter.manuscript_id == manuscript.id,
                Chapter.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if chapter is None:
        raise NotFoundError("Chapter", "Chapter not found")
    chapter.deleted_at = datetime.now(UTC)
    await db.flush()
    return {"message": "Chapter deleted", "chapter_id": str(chapter_id)}


async def _require_book_chapter(db: AsyncSession, book_id: _uuid.UUID, chapter_id: _uuid.UUID) -> Chapter:
    manuscript = await _get_or_create_manuscript(db, book_id)
    chapter = (
        await db.execute(
            select(Chapter).where(
                Chapter.id == chapter_id,
                Chapter.manuscript_id == manuscript.id,
                Chapter.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if chapter is None:
        raise NotFoundError("Chapter", "Chapter not found")
    return chapter


async def list_chapter_versions(db: AsyncSession, book_id: _uuid.UUID, chapter_id: _uuid.UUID) -> list[dict]:
    """Snapshots of a chapter of this book, newest first, with content."""
    await _require_book_chapter(db, book_id, chapter_id)
    result = await db.execute(
        select(ChapterVersion)
        .where(ChapterVersion.chapter_id == chapter_id, ChapterVersion.deleted_at.is_(None))
        .order_by(ChapterVersion.created_at.desc())
        .limit(50)
    )
    return [
        {
            "id": v.id,
            "chapter_id": v.chapter_id,
            "content": _content_to_str(v.content),
            "word_count": v.word_count or 0,
            "created_at": v.created_at,
        }
        for v in result.scalars().all()
    ]


async def restore_chapter_version(
    db: AsyncSession,
    book_id: _uuid.UUID,
    chapter_id: _uuid.UUID,
    version_id: _uuid.UUID,
) -> ChapterContent:
    """Restore a chapter of this book to a snapshot (current content is kept
    as a new snapshot first, by ``restore_version``)."""
    await _require_book_chapter(db, book_id, chapter_id)
    await restore_version(db, chapter_id, version_id)
    return await get_chapter(db, book_id, chapter_id)


async def get_chapter_readability(db: AsyncSession, org_id: _uuid.UUID, chapter_id: _uuid.UUID) -> dict:
    """Readability metrics for one chapter, if it belongs to the org."""
    from app.models.project import Book, Project

    chapter = (
        await db.execute(
            select(Chapter)
            .join(Manuscript, Chapter.manuscript_id == Manuscript.id)
            .join(Book, Manuscript.book_id == Book.id)
            .join(Project, Book.project_id == Project.id)
            .where(
                Chapter.id == chapter_id,
                Chapter.deleted_at.is_(None),
                Book.deleted_at.is_(None),
                Project.org_id == org_id,
            )
        )
    ).scalar_one_or_none()
    if chapter is None:
        raise NotFoundError("Chapter", "Chapter not found")

    content = chapter.content
    text = tiptap_to_text(content) if isinstance(content, dict) else strip_tags(content or "", " ")
    metrics = analyze_readability(text)
    computed = compute_readability(text)
    return {
        "chapter_id": chapter.id,
        "flesch_kincaid_grade": metrics.flesch_kincaid_grade,
        "flesch_reading_ease": metrics.flesch_reading_ease,
        "gunning_fog": metrics.gunning_fog,
        "smog_index": metrics.smog_index,
        "word_count": metrics.word_count,
        "sentence_count": metrics.sentence_count,
        "syllable_count": metrics.syllable_count,
        "avg_words_per_sentence": metrics.avg_words_per_sentence,
        "avg_syllables_per_word": metrics.avg_syllables_per_word,
        "reading_level": metrics.reading_level,
        "passive_voice_pct": computed.passive_voice_pct,
        "suggestions": list(computed.suggestions),
    }


async def export_book(db: AsyncSession, book_id: _uuid.UUID, fmt: str) -> dict:
    """Export the book's manuscript and return it inline as a data: URL."""
    from app.modules.ai_writing.export_service import export_manuscript

    manuscript = await _get_or_create_manuscript(db, book_id)
    await db.flush()
    data, filename, content_type = await export_manuscript(db, manuscript.id, fmt)  # type: ignore[arg-type]
    mime = content_type.split(";")[0].strip()
    encoded = base64.b64encode(data).decode("ascii")
    return {
        "download_url": f"data:{mime};base64,{encoded}",
        "format": fmt,
        "filename": filename,
        "size_bytes": len(data),
    }


async def create_book_from_outline(db: AsyncSession, org_id: _uuid.UUID, data) -> ManuscriptResponse:
    """Create a book whose manuscript has one empty chapter per outline entry."""
    from app.modules.ai_writing.schemas import BookCreateRequest

    total_target = sum(ch.target_words for ch in data.outline.chapters) or None
    entry = await create_book(
        db,
        org_id,
        BookCreateRequest(title=data.title, project_id=data.project_id, target_word_count=total_target),
    )
    book_id = entry["id"]
    manuscript = await _get_or_create_manuscript(db, book_id)
    for index, outline_chapter in enumerate(data.outline.chapters, start=1):
        db.add(
            Chapter(
                id=_uuid.uuid4(),
                manuscript_id=manuscript.id,
                title=outline_chapter.title,
                content="",
                order_index=index,
                word_count=0,
                target_word_count=outline_chapter.target_words or None,
                ai_metrics={"outline_summary": outline_chapter.summary, "key_points": outline_chapter.key_points},
            )
        )
    await db.flush()
    return await get_manuscript(db, book_id)


# ---------------------------------------------------------------------------
# Writing sessions + analytics (org-scoped)
# ---------------------------------------------------------------------------


def _session_entry(session: WritingSession, book_title: str | None, chapter_title: str | None) -> dict:
    return {
        "id": session.id,
        "user_id": session.user_id,
        "book_id": session.book_id,
        "book_title": book_title or "",
        "chapter_id": session.chapter_id,
        "chapter_title": chapter_title,
        "words_written": session.words_written or 0,
        "duration_minutes": (session.duration_seconds or 0) // 60,
        "notes": "",
        "created_at": session.created_at,
    }


async def _org_sessions(
    db: AsyncSession,
    org_id: _uuid.UUID,
    book_id: _uuid.UUID | None = None,
    limit: int | None = None,
) -> list[dict]:
    from app.models.project import Book

    stmt = (
        select(WritingSession, Book.title, Chapter.title)
        .join(Book, WritingSession.book_id == Book.id)
        .outerjoin(Chapter, WritingSession.chapter_id == Chapter.id)
        .where(WritingSession.org_id == org_id, WritingSession.deleted_at.is_(None))
        .order_by(WritingSession.created_at.desc())
    )
    if book_id is not None:
        stmt = stmt.where(WritingSession.book_id == book_id)
    if limit is not None:
        stmt = stmt.limit(limit)
    rows = (await db.execute(stmt)).all()
    return [_session_entry(session, book_title, chapter_title) for session, book_title, chapter_title in rows]


async def list_org_sessions(
    db: AsyncSession, org_id: _uuid.UUID, book_id: _uuid.UUID | None = None, limit: int = 20
) -> list[dict]:
    """The org's recent writing sessions, newest first."""
    return await _org_sessions(db, org_id, book_id, limit)


async def start_org_session(
    db: AsyncSession,
    org_id: _uuid.UUID,
    user_id: _uuid.UUID,
    ref_id: _uuid.UUID,
    chapter_id: _uuid.UUID | None = None,
) -> dict:
    """Open a session on a book (``ref_id`` = book id or manuscript id).

    The older ``start_session`` left org_id and manuscript_id unset, both
    NOT NULL, so it could never insert.
    """
    book = await resolve_book_ref(db, org_id, ref_id)
    manuscript = await _get_or_create_manuscript(db, book.id)
    if chapter_id is not None:
        await _require_book_chapter(db, book.id, chapter_id)
    session = WritingSession(
        id=_uuid.uuid4(),
        org_id=org_id,
        user_id=user_id,
        manuscript_id=manuscript.id,
        book_id=book.id,
        chapter_id=chapter_id,
        words_written=0,
        duration_seconds=0,
        started_at=datetime.now(UTC),
        active=True,
    )
    db.add(session)
    await db.flush()
    return {"session_id": session.id, "started_at": session.started_at}


async def end_org_session(
    db: AsyncSession,
    org_id: _uuid.UUID,
    user_id: _uuid.UUID,
    session_id: _uuid.UUID,
    words_written: int,
    duration_seconds: int | None,
) -> dict:
    """Close the caller's own session. Another user's or org's is a 404."""
    session = (
        await db.execute(
            select(WritingSession).where(
                WritingSession.id == session_id,
                WritingSession.org_id == org_id,
                WritingSession.user_id == user_id,
                WritingSession.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if session is None:
        raise NotFoundError("WritingSession", "Writing session not found")

    now = datetime.now(UTC)
    if duration_seconds is None:
        started = session.started_at or now
        if started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        duration_seconds = max(0, int((now - started).total_seconds()))
    session.words_written = words_written
    session.duration_seconds = duration_seconds
    session.ended_at = now
    session.active = False
    await db.flush()
    return {
        "session_id": session.id,
        "duration_seconds": duration_seconds,
        "words_written": words_written,
        "ended_at": now,
    }


_PERIOD_DAYS = {"7d": 7, "30d": 30, "90d": 90, "365d": 365, "all": None}


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def writing_analytics(db: AsyncSession, org_id: _uuid.UUID, period: str = "30d") -> dict:
    """Aggregate the org's writing sessions over ``period`` (7d/30d/90d/365d/all)."""
    if period not in _PERIOD_DAYS:
        raise AppException(
            status_code=422,
            code="VALIDATION_ERROR",
            message=f"Invalid period: {period}. Use one of {', '.join(_PERIOD_DAYS)}.",
        )
    days = _PERIOD_DAYS[period]
    now = datetime.now(UTC)
    since = now - timedelta(days=days) if days else None

    # Filtered in Python: the session timestamps are compared timezone-aware,
    # which SQLite (tests) and Postgres store differently.
    sessions = [s for s in await _org_sessions(db, org_id) if since is None or _as_utc(s["created_at"]) >= since]

    total_words = sum(s["words_written"] for s in sessions)
    total_minutes = sum(s["duration_minutes"] for s in sessions)

    daily: dict[str, int] = {}
    per_book: dict[_uuid.UUID, dict] = {}
    for s in sessions:
        day = _as_utc(s["created_at"]).date().isoformat()
        daily[day] = daily.get(day, 0) + s["words_written"]
        slot = per_book.setdefault(s["book_id"], {"manuscript_id": s["book_id"], "title": s["book_title"], "words": 0})
        slot["words"] += s["words_written"]

    # Streak: consecutive days with a session, ending today (or yesterday, so a
    # streak is not lost before today's first session).
    active_days = {_as_utc(s["created_at"]).date() for s in sessions}
    streak = 0
    cursor = now.date()
    if cursor not in active_days:
        cursor -= timedelta(days=1)
    while cursor in active_days:
        streak += 1
        cursor -= timedelta(days=1)

    by_manuscript = sorted(per_book.values(), key=lambda m: m["words"], reverse=True)
    for m in by_manuscript:
        m["pct"] = round(m["words"] / total_words * 100, 1) if total_words else 0.0

    return {
        "period": period,
        "total_words": total_words,
        "sessions_count": len(sessions),
        "avg_wpm": round(total_words / total_minutes, 1) if total_minutes else 0.0,
        "streak": streak,
        "daily_data": [{"date": d, "words": w} for d, w in sorted(daily.items())],
        "by_manuscript": by_manuscript,
        "session_log": sessions[:20],
    }


async def emit_chapter_saved(db: AsyncSession, org_id: _uuid.UUID, chapter: ChapterContent, *, created: bool) -> None:
    """Record a ``chapter.saved`` event in the webhook outbox (P-06).

    Ids, title and word count only -- never the chapter text: the payload is
    sent to customer endpoints.
    """
    await emit_event(
        db,
        org_id,
        "chapter.saved",
        {
            "book_id": chapter.book_id,
            "chapter_id": chapter.id,
            "title": chapter.title,
            "word_count": chapter.word_count,
            "created": created,
        },
    )
