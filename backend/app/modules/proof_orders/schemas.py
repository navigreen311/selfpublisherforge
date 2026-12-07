"""Request/response schemas for proof orders.

Money is serialised as a decimal string ("12.34"), never a float.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_serializer, field_validator

ShippingLevel = Literal["MAIL", "PRIORITY_MAIL", "GROUND", "EXPEDITED", "EXPRESS"]


class ShippingAddressIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    street1: str = Field(min_length=1, max_length=200)
    street2: str | None = Field(default=None, max_length=200)
    city: str = Field(min_length=1, max_length=100)
    state_code: str | None = Field(default=None, max_length=10)
    postcode: str = Field(min_length=1, max_length=20)
    country_code: str = Field(min_length=2, max_length=2, pattern=r"^[A-Za-z]{2}$")
    phone_number: str = Field(min_length=5, max_length=30, pattern=r"^[0-9+()\-. ]{5,30}$")
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]{1,64}@[^@\s]{1,189}$")

    @field_validator("country_code")
    @classmethod
    def _upper_country(cls, v: str) -> str:
        return v.upper()


class ProofOrderCreate(BaseModel):
    book_id: uuid.UUID
    export_job_id: uuid.UUID
    quantity: int = Field(default=1, ge=1, le=10)
    shipping_level: ShippingLevel = "MAIL"
    product_code: str | None = Field(default=None, pattern=r"^[A-Z0-9]{10,64}$")
    cover_url: HttpUrl
    shipping_address: ShippingAddressIn

    @field_validator("cover_url")
    @classmethod
    def _https_cover(cls, v: HttpUrl) -> HttpUrl:
        if v.scheme != "https":
            raise ValueError("cover_url must be an https URL the printer can fetch")
        if len(str(v)) > 1000:
            raise ValueError("cover_url is too long")
        return v


class ProofOrderSubmit(BaseModel):
    """The user confirms the quote they were shown; a mismatch is refused."""

    confirm_total: Decimal = Field(max_digits=12, decimal_places=2)
    currency: str = Field(min_length=3, max_length=3)


class QuoteOut(BaseModel):
    currency: str
    subtotal: Decimal
    shipping: Decimal
    tax: Decimal
    total: Decimal
    quoted_at: datetime
    expires_at: datetime

    @field_serializer("subtotal", "shipping", "tax", "total")
    def _money(self, v: Decimal) -> str:
        return f"{v:.2f}"


class StatusEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    from_status: str | None
    to_status: str
    occurred_at: datetime
    source: str
    detail: str | None


class ProofOrderSummary(BaseModel):
    id: uuid.UUID
    book_id: uuid.UUID
    book_title: str | None
    export_job_id: uuid.UUID | None
    vendor: str
    status: str
    quantity: int
    shipping_level: str
    quote: QuoteOut | None
    vendor_order_id: str | None
    failure_reason: str | None
    created_at: datetime
    updated_at: datetime


class ProofOrderDetail(ProofOrderSummary):
    vendor_status: str | None
    tracking_url: str | None
    product_code: str | None
    page_count: int
    cover_url: str
    shipping_address: dict
    last_polled_at: datetime | None
    submitted_at: datetime | None
    in_production_at: datetime | None
    shipped_at: datetime | None
    delivered_at: datetime | None
    cancelled_at: datetime | None
    failed_at: datetime | None
    can_cancel: bool
    history: list[StatusEventOut]


class PrintExportOut(BaseModel):
    export_job_id: uuid.UUID
    book_id: uuid.UUID
    book_title: str
    page_count: int | None
    created_at: datetime


class VendorInfo(BaseModel):
    configured: bool
    vendor: str | None
    message: str | None
