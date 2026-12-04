"""Pydantic schemas for /api/v1/forecast (P-05, roadmap P-24).

A forecast always states its basis: ``method``, ``method_description`` and
``input_window``. When the history is too short, ``status`` is
``insufficient_data`` and every projected figure is ``null`` -- never a number.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class MonthAmount(BaseModel):
    month: str = Field(description="YYYY-MM")
    net_revenue: Decimal


class InputWindow(BaseModel):
    start: str = Field(description="First month used, YYYY-MM")
    end: str = Field(description="Last month used, YYYY-MM (the latest month with imported royalties)")
    months: int


class Forecast(BaseModel):
    status: Literal["ok", "insufficient_data"]
    currency: str
    method: str
    method_description: str
    window_months_requested: int
    min_history_months: int
    input_window: InputWindow | None
    months_of_history: int
    history: list[MonthAmount]
    projections: list[MonthAmount] | None
    projected_total: Decimal | None
    trend_per_month: Decimal | None = Field(description="Fitted change in monthly net revenue, per month")
    message: str | None = None


class PortfolioForecastResponse(Forecast):
    scope: Literal["portfolio"] = "portfolio"
    available_currencies: list[str]


class BookForecast(Forecast):
    book_ref: str
    book_id: UUID | None = None
    title: str


class BookForecastsResponse(BaseModel):
    currency: str
    method: str
    method_description: str
    window_months_requested: int
    horizon_months: int
    min_history_months: int
    portfolio_window_end: str | None = Field(
        description="Every book's window ends at the portfolio's latest imported month (YYYY-MM)"
    )
    books: list[BookForecast]
    available_currencies: list[str]
