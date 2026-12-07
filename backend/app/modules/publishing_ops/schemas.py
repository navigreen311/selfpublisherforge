"""Pydantic schemas for the Publishing Operations Center."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field, field_validator

# ---------- Enums ----------


class PlatformType(str, Enum):
    KDP = "kdp"
    INGRAM_SPARK = "ingram_spark"
    DRAFT2DIGITAL = "draft2digital"
    SMASHWORDS = "smashwords"
    APPLE_BOOKS = "apple_books"
    BARNES_NOBLE = "barnes_noble"
    KOBO = "kobo"
    GOOGLE_PLAY = "google_play"


class ExportFormat(str, Enum):
    EPUB = "epub"
    PDF = "pdf"


class TrimSize(str, Enum):
    SIZE_5x8 = "5x8"
    SIZE_5_25x8 = "5.25x8"
    SIZE_5_5x8_5 = "5.5x8.5"
    SIZE_6x9 = "6x9"
    SIZE_7x10 = "7x10"
    SIZE_8_5x11 = "8.5x11"


class ListingStatus(str, Enum):
    DRAFT = "draft"
    PENDING = "pending"
    LIVE = "live"
    PAUSED = "paused"
    REJECTED = "rejected"
    ARCHIVED = "archived"


class TemplateGenre(str, Enum):
    ROMANCE = "romance"
    THRILLER = "thriller"
    NONFICTION = "nonfiction"
    CHILDRENS = "childrens"
    SCIFI = "scifi"
    FANTASY = "fantasy"
    LITERARY = "literary"
    MEMOIR = "memoir"
    BUSINESS = "business"
    CUSTOM = "custom"


# ---------- Publishing Accounts ----------


class PublishingAccountBase(BaseModel):
    platform: PlatformType
    account_name: str = Field(..., min_length=1, max_length=255)
    account_email: str | None = None


class PublishingAccountCreate(PublishingAccountBase):
    credentials: dict[str, str] = Field(
        default_factory=dict,
        description="Encrypted credentials for platform API access",
    )


class PublishingAccount(PublishingAccountBase):
    id: uuid.UUID
    org_id: uuid.UUID
    is_active: bool = True
    last_synced_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


# ---------- Export ----------


class ChapterInput(BaseModel):
    title: str
    content: str
    order: int


class ExportRequest(BaseModel):
    book_id: uuid.UUID
    format: ExportFormat
    template_id: uuid.UUID | None = None
    chapters: list[ChapterInput] = Field(default_factory=list)
    include_toc: bool = True
    include_cover: bool = True
    cover_image_url: str | None = None
    # PDF-specific
    trim_size: TrimSize = TrimSize.SIZE_6x9
    include_isbn_barcode: bool = False
    isbn: str | None = None


class ExportResponse(BaseModel):
    id: uuid.UUID
    book_id: uuid.UUID
    format: ExportFormat
    status: str = "processing"
    file_url: str | None = None
    file_size_bytes: int | None = None
    page_count: int | None = None
    created_at: datetime
    message: str = "Export job queued"
    error: str | None = None
    completed_at: datetime | None = None

    model_config = {"from_attributes": True}


class ExportListResponse(BaseModel):
    """Summary view of an export job for list endpoints."""

    id: uuid.UUID
    book_id: uuid.UUID
    format: ExportFormat
    status: str
    file_url: str | None = None
    file_size_bytes: int | None = None
    page_count: int | None = None
    error: str | None = None
    created_at: datetime
    completed_at: datetime | None = None

    model_config = {"from_attributes": True}


class ExportDetailResponse(BaseModel):
    """Full detail view of a single export job."""

    id: uuid.UUID
    book_id: uuid.UUID
    format: ExportFormat
    status: str
    file_url: str | None = None
    file_size_bytes: int | None = None
    page_count: int | None = None
    message: str | None = None
    error: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ExportDownloadResponse(BaseModel):
    """A short-lived signed link to a completed export's file."""

    download_url: str
    expires_in: int
    filename: str


# ---------- Formatting Templates ----------


class TemplateStyleSettings(BaseModel):
    font_family: str = "Georgia"
    font_size_pt: float = 11.0
    line_height: float = 1.5
    margin_top_in: float = 0.75
    margin_bottom_in: float = 0.75
    margin_inner_in: float = 1.0
    margin_outer_in: float = 0.75
    chapter_heading_font: str = "Georgia"
    chapter_heading_size_pt: float = 24.0
    paragraph_indent_em: float = 1.5
    paragraph_spacing_pt: float = 0.0
    drop_cap: bool = False
    header_text: str | None = None
    footer_text: str | None = None
    page_numbers: bool = True


class FormattingTemplateBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    genre: TemplateGenre = TemplateGenre.CUSTOM
    description: str | None = None
    trim_size: TrimSize = TrimSize.SIZE_6x9
    style_settings: TemplateStyleSettings = Field(default_factory=TemplateStyleSettings)


class FormattingTemplateCreate(FormattingTemplateBase):
    """Request body for creating a formatting template. Inherits all fields from FormattingTemplateBase."""


class FormattingTemplate(FormattingTemplateBase):
    id: uuid.UUID
    org_id: uuid.UUID | None = None
    is_builtin: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


# ---------- Book Metadata ----------


class PricingInfo(BaseModel):
    currency: str = "USD"
    list_price: float = 0.0
    sale_price: float | None = None


class BookMetadataBase(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)
    subtitle: str | None = None
    description: str | None = None
    authors: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list, max_length=7)
    categories: list[str] = Field(default_factory=list)
    language: str = "en"
    isbn: str | None = None
    asin: str | None = None
    publisher: str | None = None
    publication_date: datetime | None = None
    pricing: PricingInfo = Field(default_factory=PricingInfo)
    series_name: str | None = None
    series_number: int | None = None
    page_count: int | None = None
    age_range: str | None = None


class BookMetadataUpdate(BaseModel):
    title: str | None = None
    subtitle: str | None = None
    description: str | None = None
    authors: list[str] | None = None
    keywords: list[str] | None = None
    categories: list[str] | None = None
    language: str | None = None
    isbn: str | None = None
    asin: str | None = None
    publisher: str | None = None
    publication_date: datetime | None = None
    pricing: PricingInfo | None = None
    series_name: str | None = None
    series_number: int | None = None
    page_count: int | None = None
    age_range: str | None = None


class BookMetadata(BookMetadataBase):
    book_id: uuid.UUID
    updated_at: datetime

    model_config = {"from_attributes": True}


# ---------- Listings ----------


class ListingBase(BaseModel):
    book_id: uuid.UUID
    platform: PlatformType
    platform_listing_id: str | None = None
    status: ListingStatus = ListingStatus.DRAFT
    listing_url: str | None = None


class ListingDetail(ListingBase):
    id: uuid.UUID
    account_id: uuid.UUID
    title: str | None = None
    current_price: float | None = None
    current_rank: int | None = None
    reviews_count: int | None = None
    rating: float | None = None
    last_synced_at: datetime | None = None
    sync_errors: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ListingSyncResponse(BaseModel):
    listing_id: uuid.UUID
    status: str = "sync_queued"
    message: str = "Listing sync has been queued"


# ---------- Pricing ----------


class BookFormat(str, Enum):
    KINDLE = "kindle"
    PAPERBACK = "paperback"
    HARDCOVER = "hardcover"


class UpdatePricingRequest(BaseModel):
    currency: str = "USD"
    kindle_price: float | None = Field(None, ge=0, description="Kindle ebook price")
    paperback_price: float | None = Field(None, ge=0, description="Paperback print price")
    hardcover_price: float | None = Field(None, ge=0, description="Hardcover print price")
    sale_price: float | None = Field(None, ge=0, description="Optional sale/promo price")
    is_enrolled_in_kdp_select: bool = False


class PricingResponse(BaseModel):
    book_id: uuid.UUID
    currency: str = "USD"
    kindle_price: float | None = None
    paperback_price: float | None = None
    hardcover_price: float | None = None
    sale_price: float | None = None
    is_enrolled_in_kdp_select: bool = False
    estimated_royalties: dict[str, float] = Field(
        default_factory=dict,
        description="Estimated royalties keyed by format (kindle, paperback, hardcover)",
    )
    updated_at: datetime


class RoyaltyCalcRequest(BaseModel):
    price: float = Field(..., gt=0, description="List price for the book")
    format: BookFormat = Field(..., description="Book format (kindle, paperback, hardcover)")
    platform: PlatformType = PlatformType.KDP
    page_count: int | None = Field(None, ge=1, description="Page count (required for print formats)")
    currency: str = "USD"


class RoyaltyCalcResponse(BaseModel):
    price: float
    format: BookFormat
    platform: PlatformType
    royalty_rate: float = Field(..., description="Royalty rate applied (e.g. 0.70 for 70%)")
    printing_cost: float | None = Field(None, description="Printing cost for print formats")
    estimated_royalty: float = Field(..., description="Estimated royalty per unit sold")
    currency: str = "USD"


# ---------- ISBNs ----------


class ISBNFormat(str, Enum):
    PRINT = "print"
    HARDCOVER = "hardcover"
    EBOOK = "ebook"
    AUDIOBOOK = "audiobook"


class ISBNStatus(str, Enum):
    AVAILABLE = "available"
    ASSIGNED = "assigned"
    RETIRED = "retired"


def _normalise_isbn13(value: str) -> str:
    cleaned = value.replace("-", "").replace(" ", "")
    if len(cleaned) != 13 or not cleaned.isdigit():
        raise ValueError("ISBN must be 13 digits (hyphens and spaces allowed)")
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(cleaned))
    if total % 10 != 0:
        raise ValueError("ISBN-13 check digit is invalid")
    return cleaned


class ISBNCreate(BaseModel):
    isbn: str = Field(..., max_length=17)
    format: ISBNFormat = ISBNFormat.PRINT
    book_id: uuid.UUID | None = None
    notes: str | None = Field(None, max_length=2000)

    @field_validator("isbn")
    @classmethod
    def _valid_isbn(cls, v: str) -> str:
        return _normalise_isbn13(v)


class ISBNUpdate(BaseModel):
    """Fields to change. ``book_id: null`` unassigns; ``status: retired`` retires."""

    format: ISBNFormat | None = None
    book_id: uuid.UUID | None = None
    status: ISBNStatus | None = None
    notes: str | None = Field(None, max_length=2000)


class ISBNResponse(BaseModel):
    id: uuid.UUID
    isbn: str
    format: str
    status: str
    book_id: uuid.UUID | None = None
    book_title: str | None = None
    notes: str | None = None
    created_at: datetime
    updated_at: datetime
