"""Pydantic schemas for /api/v1/royalties (P-05, roadmap P-22)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

ImportPlatform = Literal["auto", "kdp", "ingram_spark", "draft2digital"]


class RoyaltyCsvImportRequest(BaseModel):
    """A distributor report, sent as the CSV text (or base64 of it)."""

    platform: ImportPlatform = Field(
        default="auto", description="Distributor of the report; 'auto' detects it from the header row."
    )
    csv_text: str = Field(..., min_length=1, max_length=14 * 1024 * 1024, description="CSV text or base64 of it")
    file_name: str | None = Field(default=None, max_length=255)


class RoyaltyRecordOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    book_id: UUID | None = None
    platform: str
    marketplace: str
    title: str
    asin: str | None = None
    isbn: str | None = None
    format_type: str
    units_sold: int
    units_refunded: int
    net_units: int
    gross_revenue: Decimal
    net_revenue: Decimal
    currency: str
    period_start: datetime
    period_end: datetime
    import_batch_id: UUID | None = None


class RoyaltyRecordPage(BaseModel):
    items: list[RoyaltyRecordOut]
    total: int
    limit: int
    offset: int


class MoneyTotal(BaseModel):
    """A sum in one currency. Amounts in different currencies are never added."""

    currency: str
    net_revenue: Decimal
    gross_revenue: Decimal
    net_units: int
    records: int


class BookBreakdownRow(BaseModel):
    book_ref: str = Field(
        description="book:<id> when the rows are linked to a book in the catalogue, else the natural-key "
        "book reference (isbn:<…>, asin:<…> or title:<…>)"
    )
    book_id: UUID | None = None
    title: str
    isbn: str | None = None
    asin: str | None = None
    currency: str
    net_revenue: Decimal
    gross_revenue: Decimal
    net_units: int
    platforms: list[str]


class PlatformBreakdownRow(BaseModel):
    platform: str
    currency: str
    net_revenue: Decimal
    gross_revenue: Decimal
    net_units: int
    books: int
    records: int


class MonthlyPoint(BaseModel):
    month: str  # YYYY-MM
    currency: str
    net_revenue: Decimal
    net_units: int


class BreakdownWindow(BaseModel):
    start: date | None = None
    end: date | None = None
    basis: str = "period_start of each royalty record (the sales period the distributor reported)"


class BookBreakdownResponse(BaseModel):
    window: BreakdownWindow
    rows: list[BookBreakdownRow]
    totals: list[MoneyTotal]


class PlatformBreakdownResponse(BaseModel):
    window: BreakdownWindow
    rows: list[PlatformBreakdownRow]
    totals: list[MoneyTotal]


class RoyaltySummaryResponse(BaseModel):
    window: BreakdownWindow
    totals: list[MoneyTotal]
    monthly: list[MonthlyPoint]
    has_data: bool
