"""P-22 -- royalty import and per-book / per-platform breakdowns.

Mounted by ``main.py`` at ``/api/v1/royalties`` (tag ``royalties``). Do not add
an ``include_router`` call anywhere else -- the registration block in
``main.py`` is frozen.

  POST /import               import a KDP / IngramSpark / Draft2Digital CSV
  GET  /records              royalty records (filtered, paged)
  GET  /breakdown/books      revenue per book, per currency
  GET  /breakdown/platforms  revenue per distributor, per currency
  GET  /summary              totals and the monthly series

Imports are idempotent: re-sending the same report changes nothing (see
``app/modules/analytics/royalty_importer.py`` for the natural key).
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, require_role
from app.database import get_db
from app.modules.analytics.royalty_importer import RoyaltyImportError, import_royalties
from app.modules.analytics.schemas import RoyaltyImportResponse
from app.modules.royalties import service
from app.modules.royalties.schemas import (
    BookBreakdownResponse,
    PlatformBreakdownResponse,
    RoyaltyCsvImportRequest,
    RoyaltyRecordPage,
    RoyaltySummaryResponse,
)

router = APIRouter()

# Importing writes the organisation's financial records: owners, admins and
# editors. Every member may read royalty figures.
ROYALTY_IMPORT_ROLES = ("owner", "admin", "editor")


def _check_window(start: date | None, end: date | None) -> None:
    if start is not None and end is not None and end < start:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="end must not be before start")


@router.post(
    "/import",
    response_model=RoyaltyImportResponse,
    summary="Import a royalty report",
    description=(
        "Import a KDP, IngramSpark or Draft2Digital royalty CSV (plain text or base64). "
        "Rows are upserted by natural key, so importing the same report twice changes nothing; "
        "the response counts created, updated and unchanged records."
    ),
)
async def import_report(
    body: RoyaltyCsvImportRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*ROYALTY_IMPORT_ROLES)),
) -> RoyaltyImportResponse:
    try:
        return await import_royalties(
            db,
            current_user["org_id"],
            body.platform,
            body.csv_text,
            actor_user_id=current_user.get("user_id"),
            file_name=body.file_name,
        )
    except RoyaltyImportError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.get("/records", response_model=RoyaltyRecordPage, summary="List royalty records")
async def list_records(
    platform: str | None = Query(default=None, max_length=50),
    start: date | None = Query(default=None, description="First day of the window (by period start)"),
    end: date | None = Query(default=None, description="Last day of the window, inclusive"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> RoyaltyRecordPage:
    _check_window(start, end)
    return await service.list_records(
        db, current_user["org_id"], platform=platform, start=start, end=end, limit=limit, offset=offset
    )


@router.get("/breakdown/books", response_model=BookBreakdownResponse, summary="Revenue per book")
async def breakdown_books(
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> BookBreakdownResponse:
    _check_window(start, end)
    return await service.book_breakdown(db, current_user["org_id"], start=start, end=end)


@router.get("/breakdown/platforms", response_model=PlatformBreakdownResponse, summary="Revenue per platform")
async def breakdown_platforms(
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> PlatformBreakdownResponse:
    _check_window(start, end)
    return await service.platform_breakdown(db, current_user["org_id"], start=start, end=end)


@router.get("/summary", response_model=RoyaltySummaryResponse, summary="Royalty totals and monthly series")
async def royalty_summary(
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> RoyaltySummaryResponse:
    _check_window(start, end)
    return await service.summary(db, current_user["org_id"], start=start, end=end)
