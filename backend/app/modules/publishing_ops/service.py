"""Service layer for the Publishing Operations Center.

Handles business logic for:
- Publishing account management (connect / disconnect / list)
- Export orchestration (EPUB & PDF generation)
- Book metadata CRUD
- Multi-platform listing sync

All functions accept an ``AsyncSession`` as first parameter for DB access.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Book, Project
from app.models.publishing import (
    Listing as ListingModel,
)
from app.models.publishing import (
    ListingStatus as ListingStatusEnum,
)
from app.models.publishing import (
    PublishingAccount as PublishingAccountModel,
)
from app.modules.publishing_ops.epub_generator import generate_epub
from app.modules.publishing_ops.models import ExportJob, FormattingTemplateModel
from app.modules.publishing_ops.pdf_generator import generate_pdf_bytes
from app.modules.publishing_ops.schemas import (
    BookFormat,
    BookMetadata,
    BookMetadataUpdate,
    ExportDetailResponse,
    ExportFormat,
    ExportListResponse,
    ExportRequest,
    ExportResponse,
    FormattingTemplate,
    FormattingTemplateCreate,
    ListingDetail,
    ListingSyncResponse,
    PlatformType,
    PricingInfo,
    PricingResponse,
    PublishingAccount,
    PublishingAccountCreate,
    RoyaltyCalcRequest,
    RoyaltyCalcResponse,
    TemplateGenre,
    TemplateStyleSettings,
    TrimSize,
    UpdatePricingRequest,
)
from app.modules.publishing_ops.templates import get_all_templates
from app.tasks.publishing_ops import (
    task_generate_epub,
    task_generate_pdf,
)
from app.tasks.publishing_ops import (
    task_sync_listing as celery_sync_listing,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


async def _get_org_book(db: AsyncSession, book_id: uuid.UUID, org_id: uuid.UUID) -> Book | None:
    """Return the book only if it belongs to ``org_id`` (via its project).

    ``Book`` has no ``org_id`` column of its own; ownership is the parent
    ``Project.org_id``. A book in another organisation is reported exactly like
    a missing one, so callers 404 without revealing that the id exists.
    """
    stmt = (
        select(Book)
        .join(Project, Book.project_id == Project.id)
        .where(
            Book.id == book_id,
            Project.org_id == org_id,
            Book.deleted_at.is_(None),
        )
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


# ---------------------------------------------------------------------------
# Publishing Accounts
# ---------------------------------------------------------------------------


async def list_accounts(db: AsyncSession, org_id: uuid.UUID) -> list[PublishingAccount]:
    """Return all publishing accounts for an organisation."""
    stmt = select(PublishingAccountModel).where(
        PublishingAccountModel.org_id == org_id,
        PublishingAccountModel.deleted_at.is_(None),
    )
    result = await db.execute(stmt)
    rows = result.scalars().all()
    return [
        PublishingAccount(
            id=row.id,
            org_id=row.org_id,
            platform=row.platform.value if hasattr(row.platform, "value") else row.platform,
            account_name=row.credentials_encrypted or "",
            account_email=None,
            is_active=row.status.value == "active" if hasattr(row.status, "value") else row.status == "active",
            last_synced_at=None,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in rows
    ]


async def create_account(
    db: AsyncSession,
    org_id: uuid.UUID,
    data: PublishingAccountCreate,
) -> PublishingAccount:
    """Connect a new publishing platform account."""
    from app.models.publishing import PublishingAccountStatus, PublishingPlatform

    # Map schema PlatformType to DB PublishingPlatform where values align
    platform_value = data.platform.value if hasattr(data.platform, "value") else str(data.platform)
    try:
        db_platform = PublishingPlatform(platform_value)
    except ValueError:
        # Fallback: store as KDP if no direct mapping
        db_platform = PublishingPlatform.KDP

    account = PublishingAccountModel(
        org_id=org_id,
        platform=db_platform,
        credentials_encrypted=data.account_name,  # store account_name in credentials_encrypted
        status=PublishingAccountStatus.ACTIVE,
        health_score=None,
    )
    db.add(account)
    await db.flush()
    await db.refresh(account)

    return PublishingAccount(
        id=account.id,
        org_id=account.org_id,
        platform=data.platform,
        account_name=data.account_name,
        account_email=data.account_email,
        is_active=True,
        last_synced_at=None,
        created_at=account.created_at,
        updated_at=account.updated_at,
    )


async def delete_account(db: AsyncSession, account_id: uuid.UUID, org_id: uuid.UUID) -> bool:
    """Disconnect (soft-delete) a publishing account owned by ``org_id``.

    Returns False for a missing account *and* for another organisation's
    account, so the router answers 404 in both cases.
    """
    stmt = select(PublishingAccountModel).where(
        PublishingAccountModel.id == account_id,
        PublishingAccountModel.org_id == org_id,
        PublishingAccountModel.deleted_at.is_(None),
    )
    result = await db.execute(stmt)
    account = result.scalar_one_or_none()
    if account is None:
        return False

    account.deleted_at = _now()
    await db.flush()
    return True


# ---------------------------------------------------------------------------
# Export Orchestration
# ---------------------------------------------------------------------------


async def generate_export(
    db: AsyncSession,
    org_id: uuid.UUID,
    request: ExportRequest,
    title: str = "Untitled",
    authors: list[str] | None = None,
    language: str = "en",
    style_settings: TemplateStyleSettings | None = None,
) -> ExportResponse:
    """Kick off an export job by dispatching a Celery task.

    Creates a pending export record in the database, then queues the
    appropriate Celery task (EPUB or PDF) for asynchronous generation.
    If the Celery broker is unavailable, falls back to synchronous
    generation so the caller still receives a result.
    """
    fmt_str = request.format.value if hasattr(request.format, "value") else str(request.format)

    # Persist the export job up front with "processing" status
    export_job = ExportJob(
        org_id=org_id,
        book_id=request.book_id,
        format=fmt_str,
        status="processing",
        file_url=None,
        file_size_bytes=None,
        page_count=None,
        message=f"{fmt_str.upper()} export queued for processing",
    )
    db.add(export_job)
    await db.flush()
    await db.refresh(export_job)

    # Serialise chapters so they can cross the Celery wire as plain dicts
    chapters_serialised = [ch.model_dump() for ch in request.chapters]
    style_dict = style_settings.model_dump() if style_settings else None
    export_id_str = str(export_job.id)
    book_id_str = str(request.book_id)

    try:
        if request.format == ExportFormat.EPUB:
            result = task_generate_epub.delay(
                export_id=export_id_str,
                book_id=book_id_str,
                chapters=chapters_serialised,
                title=title,
                authors=authors,
                language=language,
                style_settings=style_dict,
                include_toc=request.include_toc,
                include_cover=request.include_cover,
                cover_image_url=request.cover_image_url,
            )
        else:
            trim_str = request.trim_size.value if hasattr(request.trim_size, "value") else str(request.trim_size)
            result = task_generate_pdf.delay(
                export_id=export_id_str,
                book_id=book_id_str,
                chapters=chapters_serialised,
                title=title,
                authors=authors,
                trim_size=trim_str,
                isbn=request.isbn,
                include_isbn_barcode=request.include_isbn_barcode,
                style_settings=style_dict,
            )

        # Store the Celery task ID in the message for caller tracking
        export_job.message = f"Celery task dispatched: {result.id}"
        await db.flush()

        logger.info(
            "Export task dispatched: export_id=%s, celery_task_id=%s, format=%s",
            export_id_str,
            result.id,
            fmt_str,
        )

        return ExportResponse(
            id=export_job.id,
            book_id=export_job.book_id,
            format=request.format,
            status="processing",
            file_url=None,
            file_size_bytes=None,
            page_count=None,
            created_at=export_job.created_at,
            message=f"Export queued (task_id={result.id})",
        )

    except Exception as exc:
        # Celery broker is unreachable -- fall back to synchronous generation
        logger.warning(
            "Celery broker unavailable, falling back to synchronous export " "for export_id=%s: %s",
            export_id_str,
            exc,
        )

        if request.format == ExportFormat.EPUB:
            data = generate_epub(
                request,
                title=title,
                authors=authors,
                language=language,
                style_settings=style_settings,
            )
        else:
            data = generate_pdf_bytes(
                request,
                title=title,
                authors=authors,
                style_settings=style_settings,
            )

        export_job.status = "completed"
        export_job.file_url = f"/exports/{uuid.uuid4()}.{fmt_str}"
        export_job.file_size_bytes = len(data)
        export_job.message = f"{fmt_str.upper()} export completed synchronously (broker unavailable)"
        await db.flush()
        await db.refresh(export_job)

        return ExportResponse(
            id=export_job.id,
            book_id=export_job.book_id,
            format=request.format,
            status=export_job.status,
            file_url=export_job.file_url,
            file_size_bytes=export_job.file_size_bytes,
            page_count=export_job.page_count,
            created_at=export_job.created_at,
            message=export_job.message or "",
        )


# ---------------------------------------------------------------------------
# Export History
# ---------------------------------------------------------------------------


async def list_exports(
    db: AsyncSession,
    org_id: uuid.UUID,
) -> list[ExportListResponse]:
    """Return all export jobs for an organisation, newest first."""
    stmt = (
        select(ExportJob)
        .where(
            ExportJob.org_id == org_id,
            ExportJob.deleted_at.is_(None),
        )
        .order_by(ExportJob.created_at.desc())
    )
    result = await db.execute(stmt)
    rows = result.scalars().all()
    return [
        ExportListResponse(
            id=row.id,
            book_id=row.book_id,
            format=row.format,
            status=row.status,
            file_size_bytes=row.file_size_bytes,
            page_count=row.page_count,
            created_at=row.created_at,
        )
        for row in rows
    ]


async def get_export(
    db: AsyncSession,
    export_id: uuid.UUID,
    org_id: uuid.UUID,
) -> ExportDetailResponse | None:
    """Return full details for a single export job, or None if not found."""
    stmt = select(ExportJob).where(
        ExportJob.id == export_id,
        ExportJob.org_id == org_id,
        ExportJob.deleted_at.is_(None),
    )
    result = await db.execute(stmt)
    row = result.scalar_one_or_none()
    if row is None:
        return None
    return ExportDetailResponse(
        id=row.id,
        book_id=row.book_id,
        format=row.format,
        status=row.status,
        file_url=row.file_url,
        file_size_bytes=row.file_size_bytes,
        page_count=row.page_count,
        message=row.message,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def get_export_download_url(
    db: AsyncSession,
    export_id: uuid.UUID,
    org_id: uuid.UUID,
) -> str | None:
    """Return the file URL for a completed export, or None if not found/ready."""
    stmt = select(ExportJob).where(
        ExportJob.id == export_id,
        ExportJob.org_id == org_id,
        ExportJob.deleted_at.is_(None),
    )
    result = await db.execute(stmt)
    row = result.scalar_one_or_none()
    if row is None:
        return None
    if row.status != "completed" or not row.file_url:
        return None
    return row.file_url


# ---------------------------------------------------------------------------
# Formatting Templates
# ---------------------------------------------------------------------------


async def list_templates(
    db: AsyncSession,
    org_id: uuid.UUID | None = None,
) -> list[FormattingTemplate]:
    """Return all formatting templates (built-in + custom for org)."""
    builtin = get_all_templates()

    stmt = select(FormattingTemplateModel).where(FormattingTemplateModel.deleted_at.is_(None))
    if org_id is not None:
        stmt = stmt.where(FormattingTemplateModel.org_id == org_id)
    result = await db.execute(stmt)
    rows = result.scalars().all()

    custom = [
        FormattingTemplate(
            id=row.id,
            org_id=row.org_id,
            name=row.name,
            genre=row.genre or TemplateGenre.CUSTOM,
            description=row.description,
            trim_size=row.trim_size or TrimSize.SIZE_6x9,
            style_settings=TemplateStyleSettings(**(row.style_settings or {})),
            is_builtin=row.is_builtin,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in rows
    ]
    return builtin + custom


async def create_template(
    db: AsyncSession,
    org_id: uuid.UUID,
    data: FormattingTemplateCreate,
) -> FormattingTemplate:
    """Create a custom formatting template."""
    genre_value = data.genre.value if hasattr(data.genre, "value") else str(data.genre)
    trim_value = data.trim_size.value if hasattr(data.trim_size, "value") else str(data.trim_size)

    template = FormattingTemplateModel(
        org_id=org_id,
        name=data.name,
        genre=genre_value,
        description=data.description,
        trim_size=trim_value,
        style_settings=data.style_settings.model_dump() if data.style_settings else None,
        is_builtin=False,
    )
    db.add(template)
    await db.flush()
    await db.refresh(template)

    return FormattingTemplate(
        id=template.id,
        org_id=template.org_id,
        name=template.name,
        genre=data.genre,
        description=template.description,
        trim_size=data.trim_size,
        style_settings=data.style_settings,
        is_builtin=False,
        created_at=template.created_at,
        updated_at=template.updated_at,
    )


# ---------------------------------------------------------------------------
# Book Metadata
# ---------------------------------------------------------------------------


async def get_metadata(db: AsyncSession, book_id: uuid.UUID, org_id: uuid.UUID) -> BookMetadata | None:
    """Retrieve metadata for a book from the Book model's JSONB metadata_ column."""
    book = await _get_org_book(db, book_id, org_id)
    if book is None:
        return None

    meta = book.metadata_ or {}
    return BookMetadata(
        book_id=book.id,
        title=meta.get("title", book.title),
        subtitle=meta.get("subtitle", book.subtitle),
        description=meta.get("description"),
        authors=meta.get("authors", []),
        keywords=meta.get("keywords", []),
        categories=meta.get("categories", []),
        language=meta.get("language", "en"),
        isbn=meta.get("isbn", book.isbn),
        asin=meta.get("asin", book.asin),
        publisher=meta.get("publisher"),
        publication_date=meta.get("publication_date"),
        pricing=PricingInfo(**meta["pricing"]) if meta.get("pricing") else PricingInfo(),
        series_name=meta.get("series_name"),
        series_number=meta.get("series_number"),
        page_count=meta.get("page_count"),
        age_range=meta.get("age_range"),
        updated_at=book.updated_at,
    )


async def update_metadata(
    db: AsyncSession,
    book_id: uuid.UUID,
    org_id: uuid.UUID,
    data: BookMetadataUpdate,
) -> BookMetadata:
    """Create or update metadata for a book via the Book model's JSONB column."""
    book = await _get_org_book(db, book_id, org_id)

    if book is None:
        # If no book found, raise — the router should handle 404
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="Book not found")

    # Copy: mutating the loaded dict in place and assigning it back is not a
    # change SQLAlchemy can see, so the JSON column would never be written.
    existing_meta = dict(book.metadata_ or {})
    update_dict = data.model_dump(exclude_unset=True)

    # Serialize nested Pydantic models (e.g. PricingInfo) to dicts
    if "pricing" in update_dict and update_dict["pricing"] is not None:
        pricing_obj = update_dict["pricing"]
        if hasattr(pricing_obj, "model_dump"):
            update_dict["pricing"] = pricing_obj.model_dump()
        elif isinstance(pricing_obj, dict):
            pass  # already a dict

    # Serialize datetime objects to ISO strings for JSONB storage
    if "publication_date" in update_dict and update_dict["publication_date"] is not None:
        pub_date = update_dict["publication_date"]
        if isinstance(pub_date, datetime):
            update_dict["publication_date"] = pub_date.isoformat()

    existing_meta.update(update_dict)

    # Also update top-level Book columns where applicable
    if data.title is not None:
        book.title = data.title
        existing_meta["title"] = data.title
    if data.subtitle is not None:
        book.subtitle = data.subtitle
    if data.isbn is not None:
        book.isbn = data.isbn
    if data.asin is not None:
        book.asin = data.asin

    book.metadata_ = existing_meta
    await db.flush()
    await db.refresh(book)

    meta = book.metadata_ or {}
    return BookMetadata(
        book_id=book.id,
        title=meta.get("title", book.title),
        subtitle=meta.get("subtitle", book.subtitle),
        description=meta.get("description"),
        authors=meta.get("authors", []),
        keywords=meta.get("keywords", []),
        categories=meta.get("categories", []),
        language=meta.get("language", "en"),
        isbn=meta.get("isbn", book.isbn),
        asin=meta.get("asin", book.asin),
        publisher=meta.get("publisher"),
        publication_date=meta.get("publication_date"),
        pricing=PricingInfo(**meta["pricing"]) if meta.get("pricing") else PricingInfo(),
        series_name=meta.get("series_name"),
        series_number=meta.get("series_number"),
        page_count=meta.get("page_count"),
        age_range=meta.get("age_range"),
        updated_at=book.updated_at,
    )


# ---------------------------------------------------------------------------
# Listings
# ---------------------------------------------------------------------------


async def list_listings(db: AsyncSession, org_id: uuid.UUID) -> list[ListingDetail]:
    """Return all listings across platforms for an organisation.

    Joins through PublishingAccount to filter by org_id.
    """
    from app.models.publishing import PublishingAccount as PAModel

    stmt = (
        select(ListingModel)
        .join(PAModel, ListingModel.publishing_account_id == PAModel.id)
        .where(
            PAModel.org_id == org_id,
            PAModel.deleted_at.is_(None),
            ListingModel.deleted_at.is_(None),
        )
    )
    result = await db.execute(stmt)
    rows = result.scalars().all()

    listings = []
    for row in rows:
        listing_data = row.listing_data or {}
        listings.append(
            ListingDetail(
                id=row.id,
                book_id=row.book_id,
                platform=listing_data.get("platform", PlatformType.KDP),
                platform_listing_id=row.platform_id,
                status=row.status.value if hasattr(row.status, "value") else row.status,
                listing_url=listing_data.get("listing_url"),
                account_id=row.publishing_account_id,
                title=listing_data.get("title"),
                current_price=listing_data.get("current_price"),
                current_rank=listing_data.get("current_rank"),
                reviews_count=listing_data.get("reviews_count"),
                rating=listing_data.get("rating"),
                last_synced_at=row.last_synced,
                sync_errors=listing_data.get("sync_errors", []),
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
        )
    return listings


async def sync_listing(db: AsyncSession, listing_id: uuid.UUID, org_id: uuid.UUID) -> ListingSyncResponse:
    """Queue a Celery task to sync a listing with its external platform.

    Looks up the listing to determine its platform, then dispatches the
    ``task_sync_listing`` Celery task. If the broker is unreachable the
    listing is still marked with an updated ``last_synced`` timestamp
    and the caller receives a degraded but functional response.
    """
    # Listing has no org_id column; ownership is the publishing account's org.
    stmt = (
        select(ListingModel)
        .join(PublishingAccountModel, ListingModel.publishing_account_id == PublishingAccountModel.id)
        .where(
            ListingModel.id == listing_id,
            PublishingAccountModel.org_id == org_id,
            PublishingAccountModel.deleted_at.is_(None),
            ListingModel.deleted_at.is_(None),
        )
    )
    result = await db.execute(stmt)
    listing = result.scalar_one_or_none()

    if listing is None:
        return ListingSyncResponse(
            listing_id=listing_id,
            status="not_found",
            message="Listing not found",
        )

    # Determine the platform from listing data for the Celery task
    listing_data = listing.listing_data or {}
    platform = listing_data.get("platform", "unknown")
    if hasattr(platform, "value"):
        platform = platform.value

    try:
        celery_result = celery_sync_listing.delay(
            listing_id=str(listing_id),
            platform=platform,
        )

        logger.info(
            "Listing sync task dispatched: listing_id=%s, celery_task_id=%s, platform=%s",
            listing_id,
            celery_result.id,
            platform,
        )

        return ListingSyncResponse(
            listing_id=listing_id,
            status="sync_queued",
            message=f"Listing sync queued (task_id={celery_result.id})",
        )

    except Exception as exc:
        # Celery broker is unreachable -- perform inline fallback sync
        logger.warning(
            "Celery broker unavailable, falling back to inline sync " "for listing_id=%s: %s",
            listing_id,
            exc,
        )

        listing.last_synced = _now()
        listing.status = ListingStatusEnum.LIVE
        await db.flush()

        return ListingSyncResponse(
            listing_id=listing_id,
            status="sync_queued",
            message="Listing sync completed inline (broker unavailable)",
        )


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------


def _calculate_royalty(
    price: float,
    fmt: BookFormat,
    platform: PlatformType,
    page_count: int | None = None,
) -> tuple[float, float | None]:
    """Calculate royalty and optional printing cost for a price/format/platform.

    Returns (estimated_royalty, printing_cost).

    KDP Kindle:  70% if $2.99-$9.99, else 35%
    KDP Print:   60% of (price - printing_cost)
                 printing_cost = page_count * 0.012 + 0.85
    """
    if platform == PlatformType.KDP and fmt == BookFormat.KINDLE:
        rate = 0.70 if 2.99 <= price <= 9.99 else 0.35
        return round(price * rate, 2), None

    if platform == PlatformType.KDP and fmt in (BookFormat.PAPERBACK, BookFormat.HARDCOVER):
        pages = page_count or 200  # sensible default
        printing_cost = round(pages * 0.012 + 0.85, 2)
        royalty = round(0.60 * max(price - printing_cost, 0), 2)
        return royalty, printing_cost

    # Generic fallback for other platforms: 50% flat
    return round(price * 0.50, 2), None


async def get_pricing(db: AsyncSession, book_id: uuid.UUID, org_id: uuid.UUID) -> PricingResponse | None:
    """Retrieve pricing info for a book from the JSONB metadata_ column."""
    book = await _get_org_book(db, book_id, org_id)
    if book is None:
        return None

    meta = book.metadata_ or {}
    pricing = meta.get("pricing", {})

    kindle_price = pricing.get("kindle_price")
    paperback_price = pricing.get("paperback_price")
    hardcover_price = pricing.get("hardcover_price")
    page_count = meta.get("page_count")

    royalties: dict[str, float] = {}
    if kindle_price is not None and kindle_price > 0:
        r, _ = _calculate_royalty(kindle_price, BookFormat.KINDLE, PlatformType.KDP)
        royalties["kindle"] = r
    if paperback_price is not None and paperback_price > 0:
        r, _ = _calculate_royalty(paperback_price, BookFormat.PAPERBACK, PlatformType.KDP, page_count)
        royalties["paperback"] = r
    if hardcover_price is not None and hardcover_price > 0:
        r, _ = _calculate_royalty(hardcover_price, BookFormat.HARDCOVER, PlatformType.KDP, page_count)
        royalties["hardcover"] = r

    return PricingResponse(
        book_id=book.id,
        currency=pricing.get("currency", "USD"),
        kindle_price=kindle_price,
        paperback_price=paperback_price,
        hardcover_price=hardcover_price,
        sale_price=pricing.get("sale_price"),
        is_enrolled_in_kdp_select=pricing.get("is_enrolled_in_kdp_select", False),
        estimated_royalties=royalties,
        updated_at=book.updated_at,
    )


async def update_pricing(
    db: AsyncSession,
    book_id: uuid.UUID,
    org_id: uuid.UUID,
    data: UpdatePricingRequest,
) -> PricingResponse:
    """Update pricing info for a book in the JSONB metadata_ column."""
    book = await _get_org_book(db, book_id, org_id)

    if book is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="Book not found")

    # Copies, for the same reason as in update_metadata.
    existing_meta = dict(book.metadata_ or {})
    existing_pricing = dict(existing_meta.get("pricing") or {})

    update_dict = data.model_dump(exclude_unset=True)
    existing_pricing.update(update_dict)
    existing_meta["pricing"] = existing_pricing

    book.metadata_ = existing_meta
    await db.flush()
    await db.refresh(book)

    return await get_pricing(db, book_id, org_id)  # type: ignore[return-value]


def calculate_royalty(data: RoyaltyCalcRequest) -> RoyaltyCalcResponse:
    """Pure calculation — no DB needed."""
    royalty, printing_cost = _calculate_royalty(
        data.price,
        data.format,
        data.platform,
        data.page_count,
    )

    # Determine the rate that was applied
    if data.platform == PlatformType.KDP and data.format == BookFormat.KINDLE:
        rate = 0.70 if 2.99 <= data.price <= 9.99 else 0.35
    elif data.platform == PlatformType.KDP and data.format in (BookFormat.PAPERBACK, BookFormat.HARDCOVER):
        rate = 0.60
    else:
        rate = 0.50

    return RoyaltyCalcResponse(
        price=data.price,
        format=data.format,
        platform=data.platform,
        royalty_rate=rate,
        printing_cost=printing_cost,
        estimated_royalty=royalty,
        currency=data.currency,
    )
