"""Cover Design Studio service layer.

Orchestrates cover generation, template management, and competitor analysis.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.cover_design.analyzer import analyze_competitor_covers
from app.modules.cover_design.generator import (
    build_cover_prompt,
    generate_cover_image,
    generate_variations,
)
from app.modules.cover_design.models import ABTest, ABTestVote, Cover
from app.modules.cover_design.schemas import (
    ABTestResponse,
    ABTestResultsResponse,
    CompetitorAnalysisResponse,
    CompetitorCoverAnalysisRequest,
    CoverDimensions,
    CoverGenerateRequest,
    CoverGenre,
    CoverPlatform,
    CoverResponse,
    CoverStatus,
    CoverTemplateResponse,
    CoverVariationRequest,
    PublicABTestResponse,
    PublicVoteCover,
)
from app.modules.cover_design.templates import (
    get_all_templates,
    get_dimensions_for_platform,
    get_templates_by_genre,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _cover_to_response(cover: Cover) -> CoverResponse:
    """Map a Cover ORM object to the CoverResponse schema."""
    dims = None
    if cover.width_px and cover.height_px:
        dims = CoverDimensions(
            width_px=cover.width_px,
            height_px=cover.height_px,
            dpi=cover.dpi,
            bleed_px=cover.bleed_px,
        )

    return CoverResponse(
        id=cover.id,
        org_id=cover.org_id,
        book_id=cover.book_id,
        title=cover.title,
        subtitle=cover.subtitle,
        author_name=cover.author_name,
        genre=CoverGenre(cover.genre),
        status=CoverStatus(cover.status),
        image_url=cover.image_url,
        thumbnail_url=cover.thumbnail_url,
        prompt_used=cover.prompt_used,
        dimensions=dims,
        platform=CoverPlatform(cover.platform),
        is_active=cover.is_active is True,
        parent_cover_id=cover.parent_cover_id if isinstance(cover.parent_cover_id, UUID) else None,
        metadata=cover.metadata_json or {},
        created_at=cover.created_at,
        updated_at=cover.updated_at,
    )


# ---------------------------------------------------------------------------
# Cover generation
# ---------------------------------------------------------------------------


async def generate_cover(
    db: AsyncSession,
    org_id: UUID,
    request: CoverGenerateRequest,
) -> CoverResponse:
    """Generate a new AI cover and persist it."""

    # 1. Create a pending cover record
    cover = Cover(
        org_id=org_id,
        book_id=request.book_id,
        title=request.title,
        subtitle=request.subtitle,
        author_name=request.author_name,
        genre=request.genre.value,
        status=CoverStatus.GENERATING.value,
        platform=request.platform.value,
        metadata_json={
            "mood": request.mood,
            "style_keywords": request.style_keywords,
            "color_palette": request.color_palette,
            "additional_instructions": request.additional_instructions,
        },
    )
    db.add(cover)
    await db.flush()
    await db.refresh(cover)

    # 2. Build prompt
    prompt = build_cover_prompt(
        title=request.title,
        subtitle=request.subtitle,
        author_name=request.author_name,
        genre=request.genre,
        mood=request.mood,
        style_keywords=request.style_keywords,
        color_palette=request.color_palette,
        additional_instructions=request.additional_instructions,
    )

    # 3. Generate image
    try:
        dimensions = get_dimensions_for_platform(request.platform)
        result = await generate_cover_image(prompt, dimensions, request.platform)

        cover.image_url = result["image_url"]
        cover.thumbnail_url = result.get("thumbnail_url")
        cover.prompt_used = result.get("prompt_used", prompt)
        cover.width_px = result.get("width_px", dimensions.width_px)
        cover.height_px = result.get("height_px", dimensions.height_px)
        cover.dpi = result.get("dpi", dimensions.dpi)
        if result.get("image_url"):
            cover.status = CoverStatus.COMPLETED.value
        else:
            # The generator reports a missing key / provider error as a result
            # with no image; that is a failed cover, not a completed one.
            cover.status = CoverStatus.FAILED.value
            cover.metadata_json = {**(cover.metadata_json or {}), "error": result.get("error")}

    except (KeyError, ValueError, TypeError, RuntimeError, OSError) as exc:
        logger.exception("Cover generation failed for cover %s: %s", cover.id, exc)
        cover.status = CoverStatus.FAILED.value

    await db.flush()
    await db.refresh(cover)

    return _cover_to_response(cover)


# ---------------------------------------------------------------------------
# Variations
# ---------------------------------------------------------------------------


async def create_variations(
    db: AsyncSession,
    org_id: UUID,
    cover_id: UUID,
    request: CoverVariationRequest,
) -> list[CoverResponse]:
    """Generate variations of an existing cover."""

    # Fetch the original cover
    stmt = select(Cover).where(Cover.id == cover_id, Cover.org_id == org_id, Cover.deleted_at.is_(None))
    result = await db.execute(stmt)
    original = result.scalar_one_or_none()
    if original is None:
        raise AppException(
            status_code=404,
            code="COVER_NOT_FOUND",
            message=f"Cover {cover_id} not found",
        )

    prompt = original.prompt_used or build_cover_prompt(
        title=original.title,
        subtitle=original.subtitle,
        author_name=original.author_name,
        genre=CoverGenre(original.genre),
    )

    variation_results = await generate_variations(
        original_prompt=prompt,
        variation_type=request.variation_type,
        count=request.variation_count,
        instructions=request.instructions,
    )

    covers: list[CoverResponse] = []
    for vr in variation_results:
        variation = Cover(
            org_id=org_id,
            book_id=original.book_id,
            title=original.title,
            subtitle=original.subtitle,
            author_name=original.author_name,
            genre=original.genre,
            status=CoverStatus.COMPLETED.value,
            platform=original.platform,
            image_url=vr["image_url"],
            thumbnail_url=vr.get("thumbnail_url"),
            prompt_used=vr.get("prompt_used"),
            width_px=vr.get("width_px"),
            height_px=vr.get("height_px"),
            dpi=vr.get("dpi", 300),
            parent_cover_id=original.id,
            metadata_json={
                "variation_type": vr.get("variation_type"),
                "variation_index": vr.get("variation_index"),
            },
        )
        db.add(variation)
        await db.flush()
        await db.refresh(variation)
        covers.append(_cover_to_response(variation))

    return covers


# ---------------------------------------------------------------------------
# Template listing
# ---------------------------------------------------------------------------


async def list_templates(
    genre: CoverGenre | None = None,
) -> list[CoverTemplateResponse]:
    """Return available cover templates, optionally filtered by genre."""
    templates = get_templates_by_genre(genre) if genre else get_all_templates()

    return [
        CoverTemplateResponse(
            id=t.id,
            name=t.name,
            genre=t.genre,
            description=t.description,
            thumbnail_url=t.thumbnail_url,
            dimensions=t.dimensions,
            font_recommendations=t.font_recommendations,
            layout_guidance=t.layout_guidance,
            tags=t.tags,
        )
        for t in templates
    ]


# ---------------------------------------------------------------------------
# Competitor analysis
# ---------------------------------------------------------------------------


async def analyze_competitors(
    request: CompetitorCoverAnalysisRequest,
) -> CompetitorAnalysisResponse:
    """Analyse competitor covers in a niche."""
    return await analyze_competitor_covers(
        genre=request.genre,
        niche_keywords=request.niche_keywords,
        image_urls=request.competitor_image_urls or None,
        max_results=request.max_results,
    )


# ---------------------------------------------------------------------------
# Cover queries
# ---------------------------------------------------------------------------


async def list_covers_for_book(
    db: AsyncSession,
    org_id: UUID,
    book_id: UUID,
) -> list[CoverResponse]:
    """Return all covers associated with a specific book."""
    stmt = (
        select(Cover)
        .where(
            Cover.org_id == org_id,
            Cover.book_id == book_id,
            Cover.deleted_at.is_(None),
        )
        .order_by(Cover.created_at.desc())
    )
    result = await db.execute(stmt)
    covers = result.scalars().all()
    return [_cover_to_response(c) for c in covers]


async def get_cover_by_id(
    db: AsyncSession,
    org_id: UUID,
    cover_id: UUID,
) -> CoverResponse:
    """Return a single cover by ID."""
    stmt = select(Cover).where(
        Cover.id == cover_id,
        Cover.org_id == org_id,
        Cover.deleted_at.is_(None),
    )
    result = await db.execute(stmt)
    cover = result.scalar_one_or_none()
    if cover is None:
        raise AppException(
            status_code=404,
            code="COVER_NOT_FOUND",
            message=f"Cover {cover_id} not found",
        )
    return _cover_to_response(cover)


async def delete_cover(
    db: AsyncSession,
    org_id: UUID,
    cover_id: UUID,
) -> bool:
    """Soft-delete a cover. Returns True if found and deleted."""
    from datetime import datetime

    stmt = select(Cover).where(
        Cover.id == cover_id,
        Cover.org_id == org_id,
        Cover.deleted_at.is_(None),
    )
    result = await db.execute(stmt)
    cover = result.scalar_one_or_none()
    if cover is None:
        raise AppException(
            status_code=404,
            code="COVER_NOT_FOUND",
            message=f"Cover {cover_id} not found",
        )

    cover.deleted_at = datetime.now(UTC)
    await db.flush()
    return True


# ---------------------------------------------------------------------------
# Cover listing, update, duplicate, active cover, editor state, export
# ---------------------------------------------------------------------------

_SORTABLE_COLUMNS = {"created_at", "updated_at", "title", "status"}


async def _load_cover(db: AsyncSession, org_id: UUID, cover_id: UUID) -> Cover:
    stmt = select(Cover).where(Cover.id == cover_id, Cover.org_id == org_id, Cover.deleted_at.is_(None))
    cover = (await db.execute(stmt)).scalar_one_or_none()
    if cover is None:
        raise AppException(status_code=404, code="COVER_NOT_FOUND", message=f"Cover {cover_id} not found")
    return cover


async def list_covers(
    db: AsyncSession,
    org_id: UUID,
    project_id: UUID | None = None,
    format_filter: str | None = None,
    sort_by: str = "created_at",
    sort_dir: str = "desc",
    limit: int = 50,
    offset: int = 0,
) -> list[CoverResponse]:
    from sqlalchemy import asc as sql_asc
    from sqlalchemy import desc as sql_desc

    stmt = select(Cover).where(Cover.org_id == org_id, Cover.deleted_at.is_(None))
    if project_id:
        stmt = stmt.where(Cover.book_id == project_id)
    order_col = getattr(Cover, sort_by if sort_by in _SORTABLE_COLUMNS else "created_at")
    stmt = stmt.order_by(sql_desc(order_col) if sort_dir == "desc" else sql_asc(order_col))
    stmt = stmt.limit(limit).offset(offset)
    result = await db.execute(stmt)
    return [_cover_to_response(c) for c in result.scalars().all()]


async def update_cover(db: AsyncSession, org_id: UUID, cover_id: UUID, **updates: Any) -> CoverResponse:
    """Update editable metadata. Callers pass only validated CoverUpdateRequest fields."""
    allowed = {"title", "subtitle", "author_name", "genre"}
    cover = await _load_cover(db, org_id, cover_id)
    for key, value in updates.items():
        if key not in allowed:
            raise AppException(status_code=422, code="FIELD_NOT_EDITABLE", message=f"{key} cannot be edited")
        if key == "genre" and value is not None:
            value = CoverGenre(value).value
        setattr(cover, key, value)
    await db.flush()
    await db.refresh(cover)
    return _cover_to_response(cover)


async def duplicate_cover(
    db: AsyncSession,
    org_id: UUID,
    cover_id: UUID,
    title: str | None = None,
    author_name: str | None = None,
) -> CoverResponse:
    """Copy a cover (image, prompt, editor state) into a new, inactive cover."""
    original = await _load_cover(db, org_id, cover_id)
    copy = Cover(
        org_id=org_id,
        book_id=original.book_id,
        project_id=original.project_id,
        is_active=False,
        title=title or original.title,
        subtitle=original.subtitle,
        author_name=author_name or original.author_name,
        genre=original.genre,
        status=original.status,
        image_url=original.image_url,
        thumbnail_url=original.thumbnail_url,
        prompt_used=original.prompt_used,
        width_px=original.width_px,
        height_px=original.height_px,
        dpi=original.dpi,
        bleed_px=original.bleed_px,
        platform=original.platform,
        metadata_json={**(original.metadata_json or {}), "duplicated_from": str(original.id)},
        parent_cover_id=original.id,
    )
    db.add(copy)
    await db.flush()
    await db.refresh(copy)
    return _cover_to_response(copy)


async def set_active_cover(db: AsyncSession, org_id: UUID, book_id: UUID, cover_id: UUID) -> CoverResponse:
    """Mark one of a book's covers active and every other cover of that book inactive."""
    target = await _load_cover(db, org_id, cover_id)
    if target.book_id != book_id:
        raise AppException(
            status_code=404, code="COVER_NOT_FOUND", message=f"Cover {cover_id} does not belong to book {book_id}"
        )
    stmt = select(Cover).where(Cover.org_id == org_id, Cover.book_id == book_id, Cover.deleted_at.is_(None))
    for cover in (await db.execute(stmt)).scalars().all():
        cover.is_active = cover.id == cover_id
    await db.flush()
    await db.refresh(target)
    return _cover_to_response(target)


async def update_editor_state(
    db: AsyncSession, org_id: UUID, cover_id: UUID, editor_state: dict[str, Any]
) -> CoverResponse:
    cover = await _load_cover(db, org_id, cover_id)
    # Assign a new dict: an in-place change to a plain JSONB dict is not
    # tracked by SQLAlchemy, so the old code's edit was never written.
    cover.metadata_json = {**(cover.metadata_json or {}), "editor_state": editor_state}
    await db.flush()
    await db.refresh(cover)
    return _cover_to_response(cover)


# API format -> export_service format. PSD is not produced by the exporter.
_EXPORT_FORMATS = {"png": "png_300", "jpg": "jpeg", "pdf": "pdf"}


async def export_cover(
    db: AsyncSession,
    org_id: UUID,
    cover_id: UUID,
    export_format: str,
    dpi: int,
    include_bleed: bool,
    color_profile: str | None = None,
) -> tuple[bytes, str, str]:
    """Render the cover file. Returns ``(bytes, filename, content_type)``."""
    from app.modules.cover_design import export_service

    await _load_cover(db, org_id, cover_id)  # 404 for another org's cover
    fmt = _EXPORT_FORMATS.get(export_format)
    if fmt is None:
        raise AppException(
            status_code=400,
            code="UNSUPPORTED_FORMAT",
            message=f"Export to {export_format} is not supported; use png, jpg or pdf",
        )
    if fmt == "png_300" and dpi <= 72:
        fmt = "png_72"
    return await export_service.export_cover(db, cover_id, fmt, include_bleed=include_bleed)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# A/B tests (cover_ab_tests + ab_test_votes, migration 022)
# ---------------------------------------------------------------------------


async def _vote_counts(db: AsyncSession, test: ABTest) -> dict[str, int]:
    rows = await db.execute(
        select(ABTestVote.cover_id, func.count(ABTestVote.id))
        .where(ABTestVote.test_id == test.id, ABTestVote.deleted_at.is_(None))
        .group_by(ABTestVote.cover_id)
    )
    counts = {str(cid): 0 for cid in test.cover_ids}
    for cover_id, n in rows.all():
        if str(cover_id) in counts:
            counts[str(cover_id)] = int(n)
    return counts


def _ab_test_dict(test: ABTest, counts: dict[str, int]) -> dict[str, Any]:
    return ABTestResponse(
        id=test.id,
        org_id=test.org_id,
        name=test.name,
        cover_ids=[UUID(str(c)) for c in test.cover_ids],
        status=test.status,
        share_token=test.share_token,
        winner_cover_id=UUID(test.winner_cover_id) if test.winner_cover_id else None,
        total_votes=sum(counts.values()),
        ended_at=test.ended_at,
        created_at=test.created_at,
        updated_at=test.updated_at,
    ).model_dump(mode="json")


async def _load_ab_test(db: AsyncSession, test_id: UUID, org_id: UUID | None) -> ABTest:
    stmt = select(ABTest).where(ABTest.id == test_id, ABTest.deleted_at.is_(None))
    if org_id is not None:
        stmt = stmt.where(ABTest.org_id == org_id)
    test = (await db.execute(stmt)).scalar_one_or_none()
    if test is None:
        raise AppException(status_code=404, code="AB_TEST_NOT_FOUND", message=f"A/B test {test_id} not found")
    return test


async def create_ab_test(db: AsyncSession, org_id: UUID, name: str, cover_ids: list[UUID]) -> dict[str, Any]:
    import secrets

    stmt = select(Cover.id).where(Cover.id.in_(cover_ids), Cover.org_id == org_id, Cover.deleted_at.is_(None))
    found = set((await db.execute(stmt)).scalars().all())
    if found != set(cover_ids):
        raise AppException(status_code=404, code="COVER_NOT_FOUND", message="One or more covers not found")
    test = ABTest(
        org_id=org_id,
        name=name,
        cover_ids=[str(c) for c in cover_ids],
        share_token=secrets.token_urlsafe(24),
        status="active",
    )
    db.add(test)
    await db.flush()
    await db.refresh(test)
    return _ab_test_dict(test, {str(c): 0 for c in cover_ids})


async def list_ab_tests(db: AsyncSession, org_id: UUID) -> list[dict[str, Any]]:
    stmt = select(ABTest).where(ABTest.org_id == org_id, ABTest.deleted_at.is_(None)).order_by(ABTest.created_at.desc())
    tests = (await db.execute(stmt)).scalars().all()
    return [_ab_test_dict(t, await _vote_counts(db, t)) for t in tests]


async def get_ab_test(db: AsyncSession, test_id: UUID, org_id: UUID | None = None) -> dict[str, Any]:
    """The test, votes per cover, its covers and (once declared) the winner."""
    test = await _load_ab_test(db, test_id, org_id)
    counts = await _vote_counts(db, test)
    ids = [UUID(str(c)) for c in test.cover_ids]
    rows = (await db.execute(select(Cover).where(Cover.id.in_(ids), Cover.org_id == test.org_id))).scalars().all()
    by_id = {c.id: c for c in rows}
    covers = [_cover_to_response(by_id[i]) for i in ids if i in by_id]
    winner = None
    if test.winner_cover_id:
        winner = next((c for c in covers if str(c.id) == test.winner_cover_id), None)
    return ABTestResultsResponse(
        test=ABTestResponse.model_validate(_ab_test_dict(test, counts)),
        votes_by_cover=counts,
        covers=covers,
        winner=winner,
    ).model_dump(mode="json")


def _hash(value: str) -> str:
    import hashlib

    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def vote_on_ab_test(
    db: AsyncSession,
    test_id: UUID,
    choice: str | None = None,
    voter_fingerprint: str | None = None,
    cover_id: UUID | None = None,
    client_ip: str | None = None,
) -> dict[str, Any]:
    """Record one vote. Public: the caller resolves the test inside a tenant bypass."""
    test = await _load_ab_test(db, test_id, None)
    if test.status != "active":
        raise AppException(status_code=410, code="AB_TEST_CLOSED", message="This A/B test has ended")
    cover_ids = [str(c) for c in test.cover_ids]
    if cover_id is None and choice is not None:
        index = 0 if choice == "a" else 1
        cover_id = UUID(cover_ids[index]) if index < len(cover_ids) else None
    if cover_id is None or str(cover_id) not in cover_ids:
        raise AppException(status_code=400, code="INVALID_CHOICE", message="That cover is not part of this test")

    fingerprint = _hash(voter_fingerprint) if voter_fingerprint else None
    if fingerprint is not None:
        dup = await db.execute(
            select(ABTestVote.id).where(ABTestVote.test_id == test.id, ABTestVote.fingerprint == fingerprint)
        )
        if dup.first() is not None:
            return {
                "success": False,
                "message": "Already voted",
                "votes_by_cover": await _vote_counts(db, test),
            }

    db.add(
        ABTestVote(
            test_id=test.id,
            cover_id=cover_id,
            ip_hash=_hash(client_ip or "unknown"),
            fingerprint=fingerprint,
        )
    )
    await db.flush()
    return {"success": True, "message": "Vote recorded", "votes_by_cover": await _vote_counts(db, test)}


async def _load_ab_test_by_token(db: AsyncSession, share_token: str) -> ABTest:
    stmt = select(ABTest).where(ABTest.share_token == share_token, ABTest.deleted_at.is_(None))
    test = (await db.execute(stmt)).scalar_one_or_none()
    if test is None:
        raise AppException(status_code=404, code="AB_TEST_NOT_FOUND", message="This A/B test does not exist")
    return test


async def get_public_ab_test(db: AsyncSession, share_token: str) -> dict[str, Any]:
    """The public view of a test: its name, status and covers (no org data, no counts).

    Public: the caller resolves the token inside a tenant bypass.
    """
    test = await _load_ab_test_by_token(db, share_token)
    ids = [UUID(str(c)) for c in test.cover_ids]
    rows = (await db.execute(select(Cover).where(Cover.id.in_(ids), Cover.org_id == test.org_id))).scalars().all()
    by_id = {c.id: c for c in rows}
    return PublicABTestResponse(
        name=test.name,
        status=test.status,
        covers=[
            PublicVoteCover(id=c.id, title=c.title, image_url=c.image_url, thumbnail_url=c.thumbnail_url)
            for c in (by_id[i] for i in ids if i in by_id)
        ],
    ).model_dump(mode="json")


async def vote_by_token(
    db: AsyncSession,
    share_token: str,
    cover_id: UUID,
    voter_fingerprint: str | None = None,
    client_ip: str | None = None,
) -> dict[str, Any]:
    """Public vote addressed by share token (the link the author shares)."""
    test = await _load_ab_test_by_token(db, share_token)
    return await vote_on_ab_test(
        db, test.id, voter_fingerprint=voter_fingerprint, cover_id=cover_id, client_ip=client_ip
    )


async def end_ab_test(
    db: AsyncSession, org_id: UUID, test_id: UUID, winner_cover_id: UUID | None = None
) -> dict[str, Any]:
    test = await _load_ab_test(db, test_id, org_id)
    if winner_cover_id is not None and str(winner_cover_id) not in [str(c) for c in test.cover_ids]:
        raise AppException(
            status_code=400, code="INVALID_WINNER", message="The winner must be one of the test's covers"
        )
    test.status = "ended"
    test.ended_at = datetime.now(UTC)
    test.winner_cover_id = str(winner_cover_id) if winner_cover_id else None
    await db.flush()
    await db.refresh(test)
    return _ab_test_dict(test, await _vote_counts(db, test))
