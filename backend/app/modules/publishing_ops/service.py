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

from fastapi import HTTPException
from kombu.exceptions import OperationalError as BrokerOperationalError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Book, Project
from app.models.publishing import (
    Listing as ListingModel,
)
from app.models.publishing import (
    PublishingAccount as PublishingAccountModel,
)
from app.modules.publishing_ops import storage as export_storage
from app.modules.publishing_ops.export_runner import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_PROCESSING,
    build_export_payload,
    is_stale,
    run_export_job,
)
from app.modules.publishing_ops.listing_sync import record_sync_attempt
from app.modules.publishing_ops.models import ExportJob, FormattingTemplateModel, ISBNRecord
from app.modules.publishing_ops.schemas import (
    BookFormat,
    BookMetadata,
    BookMetadataUpdate,
    ExportDetailResponse,
    ExportDownloadResponse,
    ExportListResponse,
    ExportRequest,
    ExportResponse,
    FormattingTemplate,
    FormattingTemplateCreate,
    ISBNCreate,
    ISBNResponse,
    ISBNStatus,
    ISBNUpdate,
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
from app.tasks.publishing_ops import task_finalize_export
from app.tasks.publishing_ops import (
    task_sync_listing as celery_sync_listing,
)

# What "the broker is unreachable" looks like from ``.delay()``: kombu wraps
# transport failures in OperationalError; a raw socket error can surface too.
# Anything else is a real error and propagates.
BROKER_UNAVAILABLE_ERRORS: tuple[type[BaseException], ...] = (
    BrokerOperationalError,
    ConnectionError,
    TimeoutError,
    OSError,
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


def _export_response(job: ExportJob, message: str | None = None) -> ExportResponse:
    return ExportResponse(
        id=job.id,
        book_id=job.book_id,
        format=job.format,  # type: ignore[arg-type]
        status=job.status,
        file_url=job.file_url,
        file_size_bytes=job.file_size_bytes,
        page_count=job.page_count,
        created_at=job.created_at,
        message=message or job.message or "",
        error=job.error,
        completed_at=job.completed_at,
    )


async def generate_export(
    db: AsyncSession,
    org_id: uuid.UUID,
    request: ExportRequest,
    title: str | None = None,
    authors: list[str] | None = None,
    language: str = "en",
    style_settings: TemplateStyleSettings | None = None,
) -> ExportResponse:
    """Create (or reuse) the export job for this input and get it finished.

    One job per (org, book, format, input fingerprint): asking again for an
    export that is already queued or done returns that job instead of a
    duplicate; a failed one (or one stuck past the task's time limit) is re-run
    in place. The job is committed before it
    is queued, so the worker can always find it. If the broker is unreachable
    the export runs here and ends ``completed`` with real stored bytes or
    ``failed`` with the reason -- never with a made-up link.
    """
    book = await _get_org_book(db, request.book_id, org_id)
    if book is None:
        raise HTTPException(status_code=404, detail="Book not found")

    fmt_str = request.format.value if hasattr(request.format, "value") else str(request.format)
    trim_str = request.trim_size.value if hasattr(request.trim_size, "value") else str(request.trim_size)
    meta = book.metadata_ or {}
    payload = build_export_payload(
        fmt=fmt_str,
        book_id=request.book_id,
        chapters=[ch.model_dump() for ch in request.chapters],
        title=title or book.title or "Untitled",
        authors=authors if authors is not None else list(meta.get("authors") or []),
        language=language,
        style_settings=style_settings.model_dump() if style_settings else None,
        include_toc=request.include_toc,
        include_cover=request.include_cover,
        cover_image_url=request.cover_image_url,
        trim_size=trim_str,
        isbn=request.isbn,
        include_isbn_barcode=request.include_isbn_barcode,
    )
    fingerprint = export_storage.input_fingerprint(payload)

    job = (
        await db.execute(
            select(ExportJob).where(
                ExportJob.org_id == org_id,
                ExportJob.book_id == request.book_id,
                ExportJob.format == fmt_str,
                ExportJob.input_fingerprint == fingerprint,
                ExportJob.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()

    if job is not None and job.status != STATUS_FAILED and not is_stale(job):
        note = "already completed" if job.status == STATUS_COMPLETED else "already in progress"
        return _export_response(job, f"An identical {fmt_str.upper()} export is {note}")

    if job is None:
        job = ExportJob(
            org_id=org_id,
            book_id=request.book_id,
            format=fmt_str,
            status=STATUS_PROCESSING,
            input_fingerprint=fingerprint,
            message=f"{fmt_str.upper()} export queued",
        )
        db.add(job)
    else:  # a failed (or dead) job for the same input: run it again, same row, same key
        job.status = STATUS_PROCESSING
        job.started_at = None
        job.error = None
        job.completed_at = None
        job.message = f"{fmt_str.upper()} export queued again"
    await db.flush()
    await db.refresh(job)
    export_id = job.id
    await db.commit()  # the worker reads the job from its own session

    try:
        result = task_finalize_export.delay(export_id=str(export_id), org_id=str(org_id), payload=payload)
    except BROKER_UNAVAILABLE_ERRORS as exc:
        logger.warning("Broker unavailable; running export %s in the request: %s", export_id, exc)
        job = await run_export_job(db, export_id=export_id, org_id=org_id, payload=payload)
        return _export_response(job)

    # Under an eager Celery (tests) the task has already run in its own session.
    await db.refresh(job)
    if job.status == STATUS_PROCESSING:
        job.celery_task_id = result.id
        await db.flush()
    logger.info("Export %s queued as Celery task %s (%s)", export_id, result.id, fmt_str)
    return _export_response(job)


# ---------------------------------------------------------------------------
# Export History
# ---------------------------------------------------------------------------


async def _get_org_export(db: AsyncSession, export_id: uuid.UUID, org_id: uuid.UUID) -> ExportJob | None:
    stmt = select(ExportJob).where(
        ExportJob.id == export_id,
        ExportJob.org_id == org_id,
        ExportJob.deleted_at.is_(None),
    )
    return (await db.execute(stmt)).scalar_one_or_none()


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
            format=row.format,  # type: ignore[arg-type]
            status=row.status,
            file_url=row.file_url,
            file_size_bytes=row.file_size_bytes,
            page_count=row.page_count,
            error=row.error,
            created_at=row.created_at,
            completed_at=row.completed_at,
        )
        for row in rows
    ]


async def get_export(
    db: AsyncSession,
    export_id: uuid.UUID,
    org_id: uuid.UUID,
) -> ExportDetailResponse | None:
    """Return full details for a single export job, or None if not found."""
    row = await _get_org_export(db, export_id, org_id)
    if row is None:
        return None
    return ExportDetailResponse(
        id=row.id,
        book_id=row.book_id,
        format=row.format,  # type: ignore[arg-type]
        status=row.status,
        file_url=row.file_url,
        file_size_bytes=row.file_size_bytes,
        page_count=row.page_count,
        message=row.message,
        error=row.error,
        started_at=row.started_at,
        completed_at=row.completed_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def get_export_download(
    db: AsyncSession,
    export_id: uuid.UUID,
    org_id: uuid.UUID,
) -> ExportDownloadResponse | None:
    """A short-lived signed link to a completed export, or None if not found/ready."""
    row = await _get_org_export(db, export_id, org_id)
    if row is None or row.status != STATUS_COMPLETED or not row.storage_key:
        return None
    book = await _get_org_book(db, row.book_id, org_id)
    filename = export_storage.download_filename(book.title if book else None, row.format)
    url = export_storage.get_export_storage().download_url(row.storage_key, filename)
    return ExportDownloadResponse(
        download_url=url,
        expires_in=export_storage.DOWNLOAD_URL_TTL_SECONDS,
        filename=filename,
    )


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
            org_id=str(org_id),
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

    except BROKER_UNAVAILABLE_ERRORS as exc:
        # The broker is unreachable: record the attempt here, exactly as the
        # task would -- sync_pending, never live (no adapter pushed anything).
        logger.warning("Broker unavailable; recording sync for listing %s inline: %s", listing_id, exc)
        sync_status, message = await record_sync_attempt(db, listing, platform=str(platform), org_id=org_id)
        return ListingSyncResponse(listing_id=listing_id, status=sync_status, message=message)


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


# ---------------------------------------------------------------------------
# ISBNs
# ---------------------------------------------------------------------------


async def _isbn_response(db: AsyncSession, row: ISBNRecord, org_id: uuid.UUID) -> ISBNResponse:
    book_title = None
    if row.book_id is not None:
        book = await _get_org_book(db, row.book_id, org_id)
        book_title = book.title if book else None
    return ISBNResponse(
        id=row.id,
        isbn=row.isbn,
        format=row.format,
        status=row.status,
        book_id=row.book_id,
        book_title=book_title,
        notes=row.notes,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _get_org_isbn(db: AsyncSession, isbn_id: uuid.UUID, org_id: uuid.UUID) -> ISBNRecord | None:
    stmt = select(ISBNRecord).where(
        ISBNRecord.id == isbn_id,
        ISBNRecord.org_id == org_id,
        ISBNRecord.deleted_at.is_(None),
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def _require_org_book(db: AsyncSession, book_id: uuid.UUID, org_id: uuid.UUID) -> Book:
    book = await _get_org_book(db, book_id, org_id)
    if book is None:
        raise HTTPException(status_code=404, detail="Book not found")
    return book


async def list_isbns(db: AsyncSession, org_id: uuid.UUID) -> list[ISBNResponse]:
    stmt = (
        select(ISBNRecord)
        .where(ISBNRecord.org_id == org_id, ISBNRecord.deleted_at.is_(None))
        .order_by(ISBNRecord.created_at.desc())
    )
    rows = (await db.execute(stmt)).scalars().all()
    return [await _isbn_response(db, row, org_id) for row in rows]


async def create_isbn(db: AsyncSession, org_id: uuid.UUID, data: ISBNCreate) -> ISBNResponse:
    """Register an ISBN for this organization (unique per org among live rows)."""
    duplicate = (
        await db.execute(
            select(ISBNRecord.id).where(
                ISBNRecord.org_id == org_id,
                ISBNRecord.isbn == data.isbn,
                ISBNRecord.deleted_at.is_(None),
            )
        )
    ).first()
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="This ISBN is already registered")
    book = await _require_org_book(db, data.book_id, org_id) if data.book_id else None

    row = ISBNRecord(
        org_id=org_id,
        isbn=data.isbn,
        format=data.format.value,
        status=ISBNStatus.ASSIGNED.value if book else ISBNStatus.AVAILABLE.value,
        book_id=book.id if book else None,
        title=book.title if book else None,
        notes=data.notes,
    )
    db.add(row)
    await db.flush()
    await db.refresh(row)
    return await _isbn_response(db, row, org_id)


async def update_isbn(db: AsyncSession, isbn_id: uuid.UUID, org_id: uuid.UUID, data: ISBNUpdate) -> ISBNResponse | None:
    """Assign/unassign a book, change format or notes, retire or reinstate."""
    row = await _get_org_isbn(db, isbn_id, org_id)
    if row is None:
        return None
    changes = data.model_dump(exclude_unset=True)

    if "format" in changes and data.format is not None:
        row.format = data.format.value
    if "notes" in changes:
        row.notes = data.notes
    if "book_id" in changes:
        if data.book_id is None:
            row.book_id = None
            row.title = None
        else:
            if row.status == ISBNStatus.RETIRED.value and data.status != ISBNStatus.AVAILABLE:
                raise HTTPException(status_code=409, detail="A retired ISBN cannot be assigned")
            book = await _require_org_book(db, data.book_id, org_id)
            row.book_id = book.id
            row.title = book.title
    if data.status == ISBNStatus.RETIRED:
        row.status = ISBNStatus.RETIRED.value
    elif data.status is not None or "book_id" in changes:
        # available/assigned follow from whether a book holds it
        row.status = ISBNStatus.ASSIGNED.value if row.book_id else ISBNStatus.AVAILABLE.value

    await db.flush()
    await db.refresh(row)
    return await _isbn_response(db, row, org_id)


async def delete_isbn(db: AsyncSession, isbn_id: uuid.UUID, org_id: uuid.UUID) -> bool:
    row = await _get_org_isbn(db, isbn_id, org_id)
    if row is None:
        return False
    row.deleted_at = _now()
    await db.flush()
    return True


async def isbn_barcode_png(db: AsyncSession, isbn_id: uuid.UUID, org_id: uuid.UUID) -> bytes | None:
    """EAN-13 barcode image for one of this org's ISBNs."""
    from app.modules.publishing_ops.pdf_generator import render_isbn_barcode

    row = await _get_org_isbn(db, isbn_id, org_id)
    if row is None:
        return None
    return render_isbn_barcode(row.isbn)
