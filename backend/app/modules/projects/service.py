"""Projects service -- CRUD for book/series/course projects."""

from __future__ import annotations

import datetime as dt_module
import logging
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, exists, func, inspect, select
from sqlalchemy.exc import NoInspectionAvailable
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.events import emit_event
from app.core.exceptions import AppException
from app.models.project import Book, Project, ProjectStatus, ProjectType
from app.modules.bulk_ops.models import ProjectTag
from app.modules.projects.schemas import (
    BookSummary,
    ProjectListItem,
    ProjectListRequest,
    ProjectListResponse,
    ProjectResponse,
)

logger = logging.getLogger(__name__)


def _enum_value(value: object) -> str:
    return str(getattr(value, "value", value))


def _book_summaries(project: Project) -> list[BookSummary]:
    """Live books of the project, if the relationship is already loaded.

    ``Project.books`` is selectin-loaded with the project, so this costs no
    query; when it is not loaded (a fresh insert) an async lazy load would
    raise, and a new project has no books anyway.
    """
    try:
        if "books" in inspect(project).unloaded:
            return []
    except NoInspectionAvailable:  # a plain object standing in for a Project
        pass
    return [
        BookSummary(id=b.id, title=b.title, format=_enum_value(b.format), status=_enum_value(b.status))
        for b in (getattr(project, "books", None) or [])
        if getattr(b, "deleted_at", None) is None
    ]


def _project_to_response(
    project: Project,
    linked_modules: list | None = None,
    tags: list[str] | None = None,
) -> ProjectResponse:
    """Convert a Project ORM instance to a ProjectResponse schema."""
    return ProjectResponse(
        id=project.id,
        title=project.title,
        description=project.description,
        project_type=project.type.value if hasattr(project.type, "value") else str(project.type),
        book_type=getattr(project, "book_type", None),
        target_launch_date=getattr(project, "target_launch_date", None),
        status=project.status.value if hasattr(project.status, "value") else str(project.status),
        organization_id=project.org_id,
        linked_modules=linked_modules or [],
        genre=project.genre,
        subgenre=project.subgenre,
        target_audience=project.target_audience,
        keywords=project.keywords,
        target_word_count=project.target_word_count,
        target_date=project.target_date,
        marketplace=project.marketplace,
        template=project.template,
        cover_image_url=project.cover_image_url,
        language=project.language,
        content_rating=project.content_rating,
        has_ai_content=project.has_ai_content,
        is_public_domain=project.is_public_domain,
        books=_book_summaries(project),
        pen_name_id=getattr(project, "pen_name_id", None),
        tags=tags or [],
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


async def tags_for(db: AsyncSession, org_id: UUID, project_ids: list[UUID]) -> dict[UUID, list[str]]:
    """Tags of each project, sorted, in one query."""
    if not project_ids:
        return {}
    rows = await db.execute(
        select(ProjectTag.project_id, ProjectTag.tag)
        .where(
            ProjectTag.org_id == org_id,
            ProjectTag.project_id.in_(project_ids),
            ProjectTag.deleted_at.is_(None),
        )
        .order_by(ProjectTag.tag)
    )
    out: dict[UUID, list[str]] = {}
    for pid, tag in rows.all():
        out.setdefault(pid, []).append(tag)
    return out


async def create_project(
    db: AsyncSession,
    organization_id: UUID,
    title: str,
    description: str | None = None,
    project_type: str = "book",
    book_type: str | None = None,
    target_launch_date: dt_module.date | None = None,
    genre: str | None = None,
    subgenre: str | None = None,
    target_audience: str | None = None,
    keywords: list[str] | None = None,
    target_word_count: int | None = None,
    target_date: dt_module.date | None = None,
    marketplace: str | None = None,
    template: str | None = None,
    cover_image_url: str | None = None,
    language: str | None = None,
    content_rating: str | None = None,
    has_ai_content: bool = False,
    is_public_domain: bool = False,
    pen_name_id: UUID | None = None,
) -> ProjectResponse:
    """Create a new project.

    Args:
        db: Database session
        organization_id: Organization ID
        title: Project title
        description: Project description (optional)
        project_type: Type of project (book, series, course)
        genre: Genre (optional)
        subgenre: Subgenre (optional)
        target_audience: Target audience (optional)
        keywords: Keywords list (optional)
        target_word_count: Target word count (optional)
        target_date: Target completion date (optional)
        marketplace: Marketplace (optional)
        template: Template name (optional)
        cover_image_url: Cover image URL (optional)
        language: Language code (optional)
        content_rating: Content rating (optional)
        has_ai_content: Whether project uses AI content
        is_public_domain: Whether project is public domain
        pen_name_id: A pen name of this org; omitted -> the org's default, if any

    Returns:
        ProjectResponse with created project details
    """
    from app.modules.pen_names import service as pen_names

    if pen_name_id is not None:
        await pen_names.require_pen_name(db, organization_id, pen_name_id)
    else:
        pen_name_id = await pen_names.default_pen_name_id(db, organization_id)

    project = Project(
        title=title,
        description=description,
        type=project_type,
        status="draft",
        org_id=organization_id,
        book_type=book_type,
        target_launch_date=target_launch_date,
        genre=genre,
        subgenre=subgenre,
        target_audience=target_audience,
        keywords=keywords,
        target_word_count=target_word_count,
        target_date=target_date,
        marketplace=marketplace,
        template=template,
        cover_image_url=cover_image_url,
        language=language,
        content_rating=content_rating,
        has_ai_content=has_ai_content,
        is_public_domain=is_public_domain,
        pen_name_id=pen_name_id,
    )

    db.add(project)
    await db.commit()
    await db.refresh(project)

    logger.info(f"Created project {project.id} for organization {organization_id}")

    return _project_to_response(project)


async def get_project(
    db: AsyncSession,
    project_id: UUID,
    org_id: UUID,
) -> ProjectResponse:
    """Get project by ID.

    Args:
        db: Database session
        project_id: Project ID
        org_id: Organization ID for permission check

    Returns:
        ProjectResponse with project details

    Raises:
        AppException: If project not found or access denied
    """
    query = select(Project).where(
        Project.id == project_id,
        Project.deleted_at.is_(None),
    )
    result = await db.execute(query)
    project = result.scalar_one_or_none()

    if not project:
        raise AppException(
            status_code=404,
            code="PROJECT_NOT_FOUND",
            message="Project not found",
        )

    # Another org's project is a 404, the same as a missing one: a 403 here
    # told any caller which project ids exist in other organizations.
    if project.org_id != org_id:
        raise AppException(
            status_code=404,
            code="PROJECT_NOT_FOUND",
            message="Project not found",
        )

    linked = await _compute_linked_modules(db, project.id)
    tags = (await tags_for(db, org_id, [project.id])).get(project.id, [])
    return _project_to_response(project, linked_modules=linked, tags=tags)


async def _compute_linked_modules(db: AsyncSession, project_id: UUID) -> list:
    """Return ProjectModuleProgress entries for modules linked to this project.

    Fails soft: if any module query errors (e.g., table missing), we skip
    that module so the project detail still renders.
    """
    from app.modules.projects.schemas import ProjectModuleProgress

    out: list[ProjectModuleProgress] = []

    # Books
    try:
        from app.models.project import Book

        result = await db.execute(
            select(func.count(Book.id)).where(Book.project_id == project_id, Book.deleted_at.is_(None))
        )
        count = result.scalar() or 0
        out.append(
            ProjectModuleProgress(
                module_type="books",
                status="linked" if count else "not_started",
                count=int(count),
            )
        )
    except Exception as exc:
        logger.debug("linked books failed: %s", exc)

    # Pipelines
    try:
        from app.modules.production_pipeline.models import Pipeline

        result = await db.execute(select(Pipeline).where(Pipeline.deleted_at.is_(None)))
        pipelines = [p for p in result.scalars().all() if getattr(p, "book_id", None)]
        # Simple heuristic: any pipeline whose book belongs to this project
        # (we don't require it -- just surface pipeline count for the project)
        out.append(
            ProjectModuleProgress(
                module_type="pipeline",
                status="linked" if pipelines else "not_started",
                count=len(pipelines),
            )
        )
    except Exception as exc:
        logger.debug("linked pipelines failed: %s", exc)

    return out


async def update_project(
    db: AsyncSession,
    project_id: UUID,
    org_id: UUID,
    user_role: str,
    title: str | None = None,
    description: str | None = None,
    project_type: str | None = None,
    book_type: str | None = None,
    target_launch_date: dt_module.date | None = None,
    status: str | None = None,
    genre: str | None = None,
    subgenre: str | None = None,
    target_audience: str | None = None,
    keywords: list[str] | None = None,
    target_word_count: int | None = None,
    target_date: dt_module.date | None = None,
    marketplace: str | None = None,
    template: str | None = None,
    cover_image_url: str | None = None,
    language: str | None = None,
    content_rating: str | None = None,
    has_ai_content: bool | None = None,
    is_public_domain: bool | None = None,
) -> ProjectResponse:
    """Update project details (emits ``project.updated`` naming the changed fields).

    Args:
        db: Database session
        project_id: Project ID
        org_id: Organization ID for permission check
        user_role: User role for permission check
        title: New title (optional)
        description: New description (optional)
        status: New status (optional)
        genre: New genre (optional)
        subgenre: New subgenre (optional)
        target_audience: New target audience (optional)
        keywords: New keywords (optional)
        target_word_count: New target word count (optional)
        target_date: New target date (optional)
        marketplace: New marketplace (optional)
        template: New template (optional)
        cover_image_url: New cover image URL (optional)
        language: New language (optional)
        content_rating: New content rating (optional)
        has_ai_content: New AI content flag (optional)
        is_public_domain: New public domain flag (optional)

    Returns:
        Updated ProjectResponse

    Raises:
        AppException: If project not found or access denied
    """
    query = select(Project).where(
        Project.id == project_id,
        Project.deleted_at.is_(None),
    )
    result = await db.execute(query)
    project = result.scalar_one_or_none()

    if not project:
        raise AppException(
            status_code=404,
            code="PROJECT_NOT_FOUND",
            message="Project not found",
        )

    # Another org's project is a 404, the same as a missing one: a 403 here
    # told any caller which project ids exist in other organizations.
    if project.org_id != org_id:
        raise AppException(
            status_code=404,
            code="PROJECT_NOT_FOUND",
            message="Project not found",
        )

    if title is not None:
        project.title = title
    if description is not None:
        project.description = description
    if project_type is not None:
        project.type = ProjectType(project_type)
    if book_type is not None:
        project.book_type = book_type
    if target_launch_date is not None:
        project.target_launch_date = target_launch_date
    if status is not None:
        project.status = ProjectStatus(status)
    if genre is not None:
        project.genre = genre
    if subgenre is not None:
        project.subgenre = subgenre
    if target_audience is not None:
        project.target_audience = target_audience
    if keywords is not None:
        project.keywords = keywords
    if target_word_count is not None:
        project.target_word_count = target_word_count
    if target_date is not None:
        project.target_date = target_date
    if marketplace is not None:
        project.marketplace = marketplace
    if template is not None:
        project.template = template
    if cover_image_url is not None:
        project.cover_image_url = cover_image_url
    if language is not None:
        project.language = language
    if content_rating is not None:
        project.content_rating = content_rating
    if has_ai_content is not None:
        project.has_ai_content = has_ai_content
    if is_public_domain is not None:
        project.is_public_domain = is_public_domain

    changes = sorted(
        name
        for name, value in {
            "title": title,
            "description": description,
            "project_type": project_type,
            "book_type": book_type,
            "target_launch_date": target_launch_date,
            "status": status,
            "genre": genre,
            "subgenre": subgenre,
            "target_audience": target_audience,
            "keywords": keywords,
            "target_word_count": target_word_count,
            "target_date": target_date,
            "marketplace": marketplace,
            "template": template,
            "cover_image_url": cover_image_url,
            "language": language,
            "content_rating": content_rating,
            "has_ai_content": has_ai_content,
            "is_public_domain": is_public_domain,
        }.items()
        if value is not None
    )
    project.updated_at = datetime.now(UTC)
    await emit_event(db, org_id, "project.updated", {"project_id": str(project.id), "changes": changes})
    await db.commit()
    await db.refresh(project)

    tags = (await tags_for(db, org_id, [project.id])).get(project.id, [])
    return _project_to_response(project, tags=tags)


async def list_projects(
    db: AsyncSession,
    organization_id: UUID,
    request: ProjectListRequest,
) -> ProjectListResponse:
    """List all projects for an organization.

    Args:
        db: Database session
        organization_id: Organization ID
        request: Filter and pagination parameters

    Returns:
        ProjectListResponse containing projects and total count
    """
    # T-029: an auto-created project whose last book was deleted is removed
    # here, until ai_writing's delete_book calls on_book_deleted() itself.
    await cleanup_orphaned_auto_projects(db, organization_id)

    query = select(Project).where(
        Project.org_id == organization_id,
        Project.deleted_at.is_(None),
    )

    if request.project_type:
        query = query.where(Project.type == request.project_type)

    if request.status:
        query = query.where(Project.status == request.status)

    if request.book_type:
        query = query.where(Project.book_type == request.book_type)

    if request.search:
        like = f"%{request.search}%"
        query = query.where(Project.title.ilike(like))

    if request.pen_name_id:
        query = query.where(Project.pen_name_id == request.pen_name_id)

    if request.tag:
        query = query.where(
            exists().where(
                ProjectTag.project_id == Project.id,
                ProjectTag.org_id == organization_id,
                ProjectTag.tag == normalize_tag(request.tag),
                ProjectTag.deleted_at.is_(None),
            )
        )

    # Get total count
    count_query = select(func.count()).select_from(query.subquery())
    total = await db.scalar(count_query) or 0

    # Sort
    sort_key = (request.sort or "-created_at").strip()
    desc = sort_key.startswith("-")
    key = sort_key.lstrip("-")
    sort_col = {
        "created_at": Project.created_at,
        "title": Project.title,
        "target_date": Project.target_date,
    }.get(key, Project.created_at)
    order = sort_col.desc() if desc else sort_col.asc()

    # Apply pagination
    query = query.limit(request.limit).offset(request.offset).order_by(order)

    result = await db.execute(query)
    projects = result.scalars().all()
    tags = await tags_for(db, organization_id, [p.id for p in projects])

    project_items = [
        ProjectListItem(
            id=p.id,
            title=p.title,
            project_type=p.type.value if hasattr(p.type, "value") else str(p.type),
            status=p.status.value if hasattr(p.status, "value") else str(p.status),
            book_type=getattr(p, "book_type", None),
            target_launch_date=getattr(p, "target_launch_date", None),
            genre=p.genre,
            target_date=p.target_date,
            target_word_count=p.target_word_count,
            description=p.description,
            books=_book_summaries(p),
            pen_name_id=getattr(p, "pen_name_id", None),
            tags=tags.get(p.id, []),
            created_at=p.created_at,
            updated_at=p.updated_at,
        )
        for p in projects
    ]

    return ProjectListResponse(projects=project_items, total=total)


async def delete_project(
    db: AsyncSession,
    project_id: UUID,
    org_id: UUID,
    user_role: str,
    actor_user_id: UUID | str | None = None,
) -> None:
    """Soft delete a project (audited as ``project.deleted``, emits ``project.deleted``).

    Args:
        db: Database session
        project_id: Project ID
        org_id: Organization ID for permission check
        user_role: User role for permission check

    Raises:
        AppException: If project not found or access denied
    """
    query = select(Project).where(
        Project.id == project_id,
        Project.deleted_at.is_(None),
    )
    result = await db.execute(query)
    project = result.scalar_one_or_none()

    if not project:
        raise AppException(
            status_code=404,
            code="PROJECT_NOT_FOUND",
            message="Project not found",
        )

    # Another org's project is a 404, the same as a missing one: a 403 here
    # told any caller which project ids exist in other organizations.
    if project.org_id != org_id:
        raise AppException(
            status_code=404,
            code="PROJECT_NOT_FOUND",
            message="Project not found",
        )

    await soft_delete(db, project, actor_user_id=actor_user_id, reason="user")
    await db.commit()
    logger.info(f"Soft deleted project {project_id}")


# ---------------------------------------------------------------------------
# Shared by the single and bulk paths
# ---------------------------------------------------------------------------


def normalize_tag(tag: str) -> str:
    """Tags are stored trimmed, lower-cased, inner whitespace collapsed, <= 50 chars."""
    return " ".join(tag.split()).lower()[:50]


async def soft_delete(
    db: AsyncSession,
    project: Project,
    *,
    actor_user_id: UUID | str | None,
    reason: str,
    via: str = "single",
) -> None:
    """Soft-delete one already-authorised project: audit row + outbox event.

    Flushes, does not commit -- the caller owns the transaction.
    """
    project.deleted_at = datetime.now(UTC)
    await record_audit(
        db,
        actor_user_id=actor_user_id,
        org_id=project.org_id,
        action="project.deleted",
        target_type="project",
        target_id=project.id,
        metadata={"title": project.title, "reason": reason, "via": via},
    )
    await emit_event(
        db,
        project.org_id,
        "project.deleted",
        {"project_id": str(project.id), "reason": reason, "via": via},
    )
    await db.flush()


async def assign_pen_name(
    db: AsyncSession,
    org_id: UUID,
    project_id: UUID,
    pen_name_id: UUID | None,
) -> ProjectResponse:
    """Assign a pen name to a project, or clear it with ``None``.

    Both must belong to ``org_id``; either missing (or in another org) is a 404.
    """
    from app.modules.pen_names import service as pen_names

    project = (
        await db.execute(
            select(Project).where(Project.id == project_id, Project.org_id == org_id, Project.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
    if project is None:
        raise AppException(status_code=404, code="PROJECT_NOT_FOUND", message="Project not found")
    if pen_name_id is not None:
        await pen_names.require_pen_name(db, org_id, pen_name_id)
    project.pen_name_id = pen_name_id
    project.updated_at = datetime.now(UTC)
    await emit_event(
        db,
        org_id,
        "project.updated",
        {
            "project_id": str(project.id),
            "changes": ["pen_name_id"],
            "pen_name_id": str(pen_name_id) if pen_name_id else None,
        },
    )
    await db.commit()
    await db.refresh(project)
    tags = (await tags_for(db, org_id, [project.id])).get(project.id, [])
    return _project_to_response(project, tags=tags)


# ---------------------------------------------------------------------------
# T-029 -- an auto-created project dies with its last book
# ---------------------------------------------------------------------------
#
# ai_writing.create_book creates a Project for a book made without one
# (books.project_id is NOT NULL). Deleting that book used to leave the empty
# project behind on the projects list. ai_writing/** is not ours to edit, so
# the fix lives here:
#
# * ``AUTO_CREATED_KEY`` in ``projects.settings`` is the explicit marker;
#   ``mark_auto_created`` sets it. ai_writing does not call it yet (escalated:
#   one call in create_book, and ``on_book_deleted`` in delete_book).
# * Until then -- and for every project created before the marker existed --
#   a project counts as auto-created when its fingerprint matches what
#   create_book writes: type "book", and one of its books was created within
#   AUTO_CREATED_WINDOW_SECONDS of the project itself. create_book inserts
#   both in one transaction (identical ``now()`` on PostgreSQL, the same
#   second on SQLite); a project made on /projects/new and given a book later
#   is minutes apart, so it does not match and is kept. Titles are not
#   compared: renaming the book in the Writing Studio does not rename its
#   project, and the project is just as orphaned afterwards.
# * The cleanup only ever touches a project that HAS books and has no live
#   one: a project that never had a book is the user's, not an orphan.

AUTO_CREATED_KEY = "auto_created_for_book"
AUTO_CREATED_WINDOW_SECONDS = 2.0


def mark_auto_created(project: Project, book_id: UUID) -> None:
    """Record on ``project`` that it exists only to hold ``book_id``."""
    project.settings = {**(project.settings or {}), AUTO_CREATED_KEY: str(book_id)}


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def is_auto_created(project: Project) -> bool:
    """Whether ``project`` was created by ai_writing for a single book."""
    if (project.settings or {}).get(AUTO_CREATED_KEY):
        return True
    if _enum_value(project.type) != ProjectType.BOOK.value:
        return False
    created = _aware(project.created_at)
    if created is None:
        return False
    for book in getattr(project, "books", None) or []:
        book_created = _aware(book.created_at)
        if book_created is not None and abs((book_created - created).total_seconds()) <= AUTO_CREATED_WINDOW_SECONDS:
            return True
    return False


async def cleanup_orphaned_auto_projects(
    db: AsyncSession,
    org_id: UUID,
    project_id: UUID | None = None,
) -> list[UUID]:
    """Soft-delete the org's auto-created projects whose books are all deleted.

    Returns the ids removed. Commits only when it removed something.
    """
    any_book = exists().where(Book.project_id == Project.id)
    live_book = exists().where(and_(Book.project_id == Project.id, Book.deleted_at.is_(None)))
    query = select(Project).where(
        Project.org_id == org_id,
        Project.deleted_at.is_(None),
        any_book,
        ~live_book,
    )
    if project_id is not None:
        query = query.where(Project.id == project_id)
    candidates = (await db.execute(query)).scalars().all()

    removed: list[UUID] = []
    for project in candidates:
        if not is_auto_created(project):
            continue
        await soft_delete(db, project, actor_user_id=None, reason="last_book_deleted", via="orphan_cleanup")
        removed.append(project.id)
    if removed:
        await db.commit()
        logger.info("Removed %d orphaned auto-created project(s) in org %s", len(removed), org_id)
    return removed


async def on_book_deleted(db: AsyncSession, org_id: UUID, project_id: UUID) -> bool:
    """Hook for ai_writing.delete_book: remove the book's project if now orphaned.

    True when the project was removed.
    """
    return bool(await cleanup_orphaned_auto_projects(db, org_id, project_id=project_id))
