"""Pydantic schemas for /api/v1/tax (P-05, roadmap P-22).

Every response that carries a tax figure has a ``disclaimer`` field holding
``TAX_DISCLAIMER``; the UI shows it next to the figures.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.tax.models import EXPENSE_CATEGORIES

TAX_DISCLAIMER = (
    "Estimates only, not tax advice. These figures are computed from the royalty reports and expenses "
    "you entered, using the assumptions stated with them. SelfPublisherForge is not a tax advisor; "
    "confirm amounts and deadlines with a qualified tax professional."
)


def _check_category(value: str) -> str:
    if value not in EXPENSE_CATEGORIES:
        raise ValueError(f"category must be one of: {', '.join(EXPENSE_CATEGORIES)}")
    return value


def _check_currency(value: str) -> str:
    value = value.strip().upper()
    if len(value) != 3 or not value.isalpha():
        raise ValueError("currency must be a 3-letter ISO code")
    return value


class ExpenseCreate(BaseModel):
    category: str
    description: str = Field(..., min_length=1, max_length=500)
    vendor: str | None = Field(default=None, max_length=200)
    amount: Decimal = Field(..., gt=0, max_digits=12, decimal_places=2)
    currency: str = "USD"
    expense_date: date
    book_id: UUID | None = None
    notes: str | None = Field(default=None, max_length=5000)

    _category = field_validator("category")(_check_category)
    _currency = field_validator("currency")(_check_currency)


class ExpenseUpdate(BaseModel):
    category: str | None = None
    description: str | None = Field(default=None, min_length=1, max_length=500)
    vendor: str | None = Field(default=None, max_length=200)
    amount: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    currency: str | None = None
    expense_date: date | None = None
    book_id: UUID | None = None
    notes: str | None = Field(default=None, max_length=5000)

    @field_validator("category")
    @classmethod
    def _category(cls, value: str | None) -> str | None:
        return None if value is None else _check_category(value)

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str | None) -> str | None:
        return None if value is None else _check_currency(value)


class ExpenseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    category: str
    description: str
    vendor: str | None = None
    amount: Decimal
    currency: str
    expense_date: date
    tax_year: int
    book_id: UUID | None = None
    notes: str | None = None
    created_at: datetime
    updated_at: datetime


class CategoryTotal(BaseModel):
    category: str
    currency: str
    amount: Decimal
    count: int


class ExpenseListResponse(BaseModel):
    tax_year: int
    items: list[ExpenseOut]
    totals_by_category: list[CategoryTotal]
    disclaimer: str = TAX_DISCLAIMER


class ExpenseCategoriesResponse(BaseModel):
    categories: list[str]


class QuarterEstimate(BaseModel):
    quarter: int
    period_start: date
    period_end: date  # inclusive
    due_date: date
    income: Decimal
    expenses: Decimal
    net_profit: Decimal
    estimated_payment: Decimal


class ExcludedCurrency(BaseModel):
    currency: str
    royalty_records: int
    expenses: int


class QuarterlyEstimatesResponse(BaseModel):
    tax_year: int
    currency: str
    assumed_rate: Decimal
    rate_source: str = Field(description="'default' (the placeholder rate) or 'user' (the rate you supplied)")
    method: str
    quarters: list[QuarterEstimate]
    annual_income: Decimal
    annual_expenses: Decimal
    annual_net_profit: Decimal
    annual_estimated_payment: Decimal
    excluded_currencies: list[ExcludedCurrency]
    has_data: bool
    disclaimer: str = TAX_DISCLAIMER
