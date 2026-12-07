"""P-24 -- projected revenue from royalty history.

Mounted by ``main.py`` at ``/api/v1/forecast`` (tag ``forecast``). Do not add an
``include_router`` call anywhere else -- the registration block in
``main.py`` is frozen.

  GET /portfolio   projected net royalties for the whole catalogue
  GET /books       one projection per book

Each response states its method and input window, and answers
``insufficient_data`` (no figures) when the history is too short. See
``app/modules/forecast/service.py`` for the method.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.database import get_db
from app.modules.forecast import service
from app.modules.forecast.schemas import BookForecastsResponse, PortfolioForecastResponse

router = APIRouter()

_CURRENCY = Query(default="USD", min_length=3, max_length=3, pattern="^[A-Za-z]{3}$")
_WINDOW = Query(
    default=service.DEFAULT_WINDOW_MONTHS,
    ge=service.MIN_HISTORY_MONTHS,
    le=36,
    description="Trailing months of royalty history to fit",
)
_HORIZON = Query(default=service.DEFAULT_HORIZON_MONTHS, ge=1, le=12, description="Months to project")


@router.get("/portfolio", response_model=PortfolioForecastResponse, summary="Portfolio revenue forecast")
async def portfolio(
    currency: str = _CURRENCY,
    window_months: int = _WINDOW,
    horizon_months: int = _HORIZON,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> PortfolioForecastResponse:
    return await service.portfolio_forecast(
        db, current_user["org_id"], currency=currency, window_months=window_months, horizon_months=horizon_months
    )


@router.get("/books", response_model=BookForecastsResponse, summary="Per-book revenue forecasts")
async def books(
    currency: str = _CURRENCY,
    window_months: int = _WINDOW,
    horizon_months: int = _HORIZON,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> BookForecastsResponse:
    return await service.book_forecasts(
        db, current_user["org_id"], currency=currency, window_months=window_months, horizon_months=horizon_months
    )
