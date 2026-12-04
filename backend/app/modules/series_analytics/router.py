"""P-25 — series read-through rates (built by P-10).

Mounted by ``main.py`` at ``/api/v1/series`` with tag ``series-analytics``.
Add routes here; the registration block in ``main.py`` is frozen and guarded
by ``tests/unit/test_main_router_registration_is_frozen.py``.

The series of record is the specialty ``book_series`` row; this router reads
it and keeps only the ordered book membership (``series_book_links``).
Everything is scoped to the caller's organisation, explicitly and by the
tenant guard.
"""

from __future__ import annotations

import datetime as dt
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, require_role
from app.database import get_db
from app.modules.series_analytics import schemas, service

router = APIRouter()

# D-3: module-local, same vocabulary as modules/projects/router.py.
WRITE_ROLES = ("owner", "admin", "editor", "writer")

_NOT_FOUND = "Series not found"


@router.get("", response_model=schemas.SeriesListResponse, summary="List series with their read-through")
async def list_series(
    window_days: int = Query(90, ge=7, le=service.MAX_WINDOW_DAYS),
    end: dt.date | None = Query(None, description="Last day of the window (default: today, UTC)."),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> schemas.SeriesListResponse:
    """Every specialty series in the organisation with its book count and the
    read-through from book 1 to the last book over the most recent window."""
    return await service.list_series(db, current_user["org_id"], window_days=window_days, end=end)


@router.get(
    "/candidate-books",
    response_model=schemas.CandidateBooksResponse,
    summary="Books that can be added to a series",
)
async def candidate_books(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> schemas.CandidateBooksResponse:
    return await service.candidate_books(db, current_user["org_id"])


@router.get(
    "/{book_series_id}/read-through",
    response_model=schemas.ReadThroughResponse,
    summary="Read-through funnel and trend for one series",
)
async def read_through(
    book_series_id: UUID,
    window_days: int = Query(90, ge=7, le=service.MAX_WINDOW_DAYS),
    windows: int = Query(4, ge=1, le=service.MAX_WINDOWS),
    end: dt.date | None = Query(None, description="Last day of the latest window (default: today, UTC)."),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> schemas.ReadThroughResponse:
    """What fraction of book-1 readers reached each later book, per window.
    The method is on the response; a window the data cannot support says
    ``insufficient_data`` with a reason instead of giving a number."""
    try:
        return await service.read_through(
            db, current_user["org_id"], book_series_id, window_days=window_days, windows=windows, end=end
        )
    except service.SeriesNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _NOT_FOUND) from None


@router.get("/{book_series_id}/books", response_model=schemas.SeriesBooksResponse, summary="Series books in order")
async def get_books(
    book_series_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> schemas.SeriesBooksResponse:
    try:
        return await service.get_books(db, current_user["org_id"], book_series_id)
    except service.SeriesNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _NOT_FOUND) from None


@router.put(
    "/{book_series_id}/books",
    response_model=schemas.SeriesBooksResponse,
    summary="Set the series' books in reading order",
)
async def set_books(
    book_series_id: UUID,
    body: schemas.SeriesBooksUpdate,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> schemas.SeriesBooksResponse:
    try:
        return await service.set_books(db, current_user["org_id"], book_series_id, body.book_ids)
    except service.SeriesNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _NOT_FOUND) from None
    except service.InvalidBooksError as exc:
        raise HTTPException(422, str(exc)) from None
