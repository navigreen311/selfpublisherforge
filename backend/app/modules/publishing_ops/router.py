"""FastAPI router for the Publishing Operations Center.

Endpoints (after prefix="/api/v1/publishing" applied by main.py)
---------
GET    /accounts              List connected publishing accounts
POST   /accounts              Connect a publishing account
DELETE /accounts/{id}          Disconnect account
POST   /export/epub           Generate EPUB from manuscript
POST   /export/pdf            Generate print-ready PDF
GET    /exports               List all manuscript exports
GET    /exports/{id}          Get export details
GET    /exports/{id}/download  Short-lived signed link to a completed export
GET    /isbns                 List the org's ISBNs
POST   /isbns                 Register an ISBN
PATCH  /isbns/{id}            Assign / unassign / retire an ISBN
DELETE /isbns/{id}            Remove an ISBN
GET    /isbns/{id}/barcode    EAN-13 barcode PNG for an ISBN
GET    /templates             List formatting templates
POST   /templates             Create custom template
GET    /listings              List all listings across platforms
POST   /listings/{id}/sync    Sync listing with platform
GET    /pricing/{book_id}     Get pricing info for a book
PATCH  /pricing/{book_id}     Update pricing info for a book
POST   /pricing/calculate-royalty  Calculate royalty estimate

Book metadata endpoints are on a separate router registered at "/api/v1":
GET    /books/{id}/metadata   Get book metadata
PATCH  /books/{id}/metadata   Update metadata
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.dependencies import get_current_user, require_role
from app.database import get_db
from app.modules.publishing_ops import service
from app.modules.publishing_ops.schemas import (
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
    ISBNUpdate,
    ListingDetail,
    ListingSyncResponse,
    PricingResponse,
    PublishingAccount,
    PublishingAccountCreate,
    RoyaltyCalcRequest,
    RoyaltyCalcResponse,
    UpdatePricingRequest,
)

router = APIRouter(tags=["publishing"])

# D-3: the roles that may change publishing data (viewers read only).
WRITE_ROLES = ("owner", "admin", "editor", "writer")

# Separate router for book-level endpoints that live outside /publishing.
metadata_router = APIRouter(tags=["publishing"])


# ---------- Publishing Accounts ----------


@router.get(
    "/accounts",
    response_model=list[PublishingAccount],
    summary="List publishing accounts",
    description="List all connected publishing platform accounts for the organization.",
)
async def list_accounts(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """List all connected publishing platform accounts."""
    org_id = current_user["org_id"]
    return await service.list_accounts(db, org_id)


@router.post(
    "/accounts",
    response_model=PublishingAccount,
    status_code=201,
    summary="Connect publishing account",
    description="Connect a new publishing platform account (KDP, IngramSpark, etc.).",
)
async def create_account(
    data: PublishingAccountCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Connect a new publishing platform account."""
    org_id = current_user["org_id"]
    account = await service.create_account(db, org_id, data)
    await record_audit(
        db,
        actor_user_id=current_user.get("user_id"),
        org_id=org_id,
        action="publishing.account.connected",
        target_type="publishing_account",
        target_id=account.id,
        metadata={"platform": str(getattr(data.platform, "value", data.platform))},
    )
    return account


@router.delete(
    "/accounts/{account_id}",
    status_code=204,
    summary="Disconnect publishing account",
    description="Disconnect and remove a publishing platform account.",
)
async def delete_account(
    account_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Disconnect (remove) a publishing account."""
    deleted = await service.delete_account(db, account_id, current_user["org_id"])
    if not deleted:
        raise HTTPException(status_code=404, detail="Account not found")
    await record_audit(
        db,
        actor_user_id=current_user.get("user_id"),
        org_id=current_user["org_id"],
        action="publishing.account.disconnected",
        target_type="publishing_account",
        target_id=account_id,
    )
    return


# ---------- Export ----------


@router.post(
    "/export/epub",
    response_model=ExportResponse,
    status_code=201,
    summary="Export EPUB",
    description="Generate an EPUB file from manuscript chapters.",
)
async def export_epub(
    request: ExportRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Generate an EPUB file from manuscript chapters."""
    org_id = current_user["org_id"]
    request.format = "epub"  # type: ignore[assignment]
    return await service.generate_export(db, org_id, request)


@router.post(
    "/export/pdf",
    response_model=ExportResponse,
    status_code=201,
    summary="Export print-ready PDF",
    description="Generate a print-ready PDF from manuscript chapters with formatting template.",
)
async def export_pdf(
    request: ExportRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Generate a print-ready PDF from manuscript chapters."""
    org_id = current_user["org_id"]
    request.format = "pdf"  # type: ignore[assignment]
    return await service.generate_export(db, org_id, request)


# ---------- Export History ----------


@router.get(
    "/exports",
    response_model=list[ExportListResponse],
    summary="List manuscript exports",
    description="List all manuscript exports for the organization.",
)
async def list_exports(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """List all manuscript exports for the org."""
    org_id = current_user["org_id"]
    return await service.list_exports(db, org_id)


@router.get(
    "/exports/{export_id}",
    response_model=ExportDetailResponse,
    summary="Get export details",
    description="Retrieve full details for a single export job.",
)
async def get_export(
    export_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Get full details of a specific export."""
    org_id = current_user["org_id"]
    export = await service.get_export(db, export_id, org_id)
    if export is None:
        raise HTTPException(status_code=404, detail="Export not found")
    return export


@router.get(
    "/exports/{export_id}/download",
    response_model=ExportDownloadResponse,
    summary="Download export",
    description=(
        "Return a short-lived signed link to a completed export's file. "
        "404 for an export that is missing, another organization's, or not completed."
    ),
)
async def download_export(
    export_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Return a short-lived signed download link for a completed export."""
    org_id = current_user["org_id"]
    download = await service.get_export_download(db, export_id, org_id)
    if download is None:
        raise HTTPException(
            status_code=404,
            detail="Export not found or not yet completed",
        )
    return download


# ---------- ISBNs ----------


@router.get(
    "/isbns",
    response_model=list[ISBNResponse],
    summary="List ISBNs",
    description="List the organization's registered ISBNs.",
)
async def list_isbns(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await service.list_isbns(db, current_user["org_id"])


@router.post(
    "/isbns",
    response_model=ISBNResponse,
    status_code=201,
    summary="Register ISBN",
    description="Register an ISBN-13 (checksum verified), optionally assigned to one of the organization's books.",
)
async def create_isbn(
    data: ISBNCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    return await service.create_isbn(db, current_user["org_id"], data)


@router.patch(
    "/isbns/{isbn_id}",
    response_model=ISBNResponse,
    summary="Update ISBN",
    description="Assign or unassign a book, change format or notes, retire or reinstate an ISBN.",
)
async def update_isbn(
    isbn_id: uuid.UUID,
    data: ISBNUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    updated = await service.update_isbn(db, isbn_id, current_user["org_id"], data)
    if updated is None:
        raise HTTPException(status_code=404, detail="ISBN not found")
    return updated


@router.delete(
    "/isbns/{isbn_id}",
    status_code=204,
    summary="Delete ISBN",
    description="Remove an ISBN from the organization's list.",
)
async def delete_isbn(
    isbn_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    if not await service.delete_isbn(db, isbn_id, current_user["org_id"]):
        raise HTTPException(status_code=404, detail="ISBN not found")
    return


@router.get(
    "/isbns/{isbn_id}/barcode",
    summary="ISBN barcode",
    description="EAN-13 barcode image (PNG) for one of the organization's ISBNs.",
    responses={200: {"content": {"image/png": {}}}},
)
async def isbn_barcode(
    isbn_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    png = await service.isbn_barcode_png(db, isbn_id, current_user["org_id"])
    if png is None:
        raise HTTPException(status_code=404, detail="ISBN not found")
    return Response(content=png, media_type="image/png")


# ---------- Formatting Templates ----------


@router.get(
    "/templates",
    response_model=list[FormattingTemplate],
    summary="List formatting templates",
    description="List all available formatting templates (built-in and custom).",
)
async def list_templates(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """List all available formatting templates (built-in + custom)."""
    org_id = current_user["org_id"]
    return await service.list_templates(db, org_id)


@router.post(
    "/templates",
    response_model=FormattingTemplate,
    status_code=201,
    summary="Create formatting template",
    description="Create a new custom formatting template with fonts, margins, and styles.",
)
async def create_template(
    data: FormattingTemplateCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Create a new custom formatting template."""
    org_id = current_user["org_id"]
    return await service.create_template(db, org_id, data)


# ---------- Book Metadata (on separate router) ----------


@metadata_router.get(
    "/books/{book_id}/metadata",
    response_model=BookMetadata,
    summary="Get book metadata",
    description="Retrieve metadata (title, description, keywords, categories) for a book.",
)
async def get_metadata(
    book_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Retrieve metadata for a specific book."""
    meta = await service.get_metadata(db, book_id, current_user["org_id"])
    if meta is None:
        raise HTTPException(status_code=404, detail="Metadata not found for this book")
    return meta


@metadata_router.patch(
    "/books/{book_id}/metadata",
    response_model=BookMetadata,
    summary="Update book metadata",
    description="Create or update metadata for a specific book.",
)
async def update_metadata(
    book_id: uuid.UUID,
    data: BookMetadataUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Create or update metadata for a specific book."""
    return await service.update_metadata(db, book_id, current_user["org_id"], data)


# ---------- Listings ----------


@router.get(
    "/listings",
    response_model=list[ListingDetail],
    summary="List book listings",
    description="List all book listings across connected publishing platforms.",
)
async def list_listings(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """List all book listings across connected platforms."""
    org_id = current_user["org_id"]
    return await service.list_listings(db, org_id)


@router.post(
    "/listings/{listing_id}/sync",
    response_model=ListingSyncResponse,
    summary="Sync listing with platform",
    description="Trigger a sync for a specific listing with its publishing platform.",
)
async def sync_listing(
    listing_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Trigger a sync for a specific listing with its platform."""
    result = await service.sync_listing(db, listing_id, current_user["org_id"])
    if result.status == "not_found":
        # Missing and other-org listings look the same: 404, no existence leak.
        raise HTTPException(status_code=404, detail="Listing not found")
    return result


# ---------- Pricing ----------


@router.get(
    "/pricing/{book_id}",
    response_model=PricingResponse,
    summary="Get book pricing",
    description="Retrieve pricing information and estimated royalties for a book.",
)
async def get_pricing(
    book_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Retrieve pricing info and estimated royalties for a book."""
    pricing = await service.get_pricing(db, book_id, current_user["org_id"])
    if pricing is None:
        raise HTTPException(status_code=404, detail="Book not found")
    return pricing


@router.patch(
    "/pricing/{book_id}",
    response_model=PricingResponse,
    summary="Update book pricing",
    description="Update pricing fields (kindle, paperback, hardcover, sale price) for a book.",
)
async def update_pricing(
    book_id: uuid.UUID,
    body: UpdatePricingRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Update pricing info for a book."""
    return await service.update_pricing(db, book_id, current_user["org_id"], body)


@router.post(
    "/pricing/calculate-royalty",
    response_model=RoyaltyCalcResponse,
    summary="Calculate royalty estimate",
    description=(
        "Calculate estimated royalty for a given price/format/platform combination. "
        "KDP Kindle: 70% if $2.99-$9.99, else 35%. "
        "KDP Print: 60% of (price - printing_cost), where printing_cost = page_count * 0.012 + 0.85."
    ),
)
async def calculate_royalty(
    body: RoyaltyCalcRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Calculate royalty for a given price/format/platform combo."""
    return service.calculate_royalty(body)
