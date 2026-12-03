"""Pydantic v2 schemas for the Cover Design Studio."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class CoverGenre(str, Enum):
    ROMANCE = "romance"
    THRILLER = "thriller"
    MYSTERY = "mystery"
    SCI_FI = "sci-fi"
    FANTASY = "fantasy"
    HORROR = "horror"
    LITERARY_FICTION = "literary-fiction"
    NONFICTION = "nonfiction"
    SELF_HELP = "self-help"
    BUSINESS = "business"
    CHILDRENS = "childrens"
    YOUNG_ADULT = "young-adult"
    MEMOIR = "memoir"
    COOKBOOK = "cookbook"
    OTHER = "other"


class CoverStatus(str, Enum):
    PENDING = "pending"
    GENERATING = "generating"
    COMPLETED = "completed"
    FAILED = "failed"


class CoverPlatform(str, Enum):
    AMAZON_KDP = "amazon-kdp"
    INGRAM_SPARK = "ingram-spark"
    BARNES_NOBLE = "barnes-noble"
    APPLE_BOOKS = "apple-books"
    GOOGLE_PLAY = "google-play"
    CUSTOM = "custom"


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------


class CoverGenerateRequest(BaseModel):
    """Request body for generating an AI cover concept."""

    book_id: UUID | None = None
    title: str = Field(..., min_length=1, max_length=300)
    subtitle: str | None = Field(None, max_length=300)
    author_name: str = Field(..., min_length=1, max_length=200)
    genre: CoverGenre
    mood: str | None = Field(
        None,
        max_length=200,
        description="Mood/tone keywords, e.g. 'dark, moody, suspenseful'",
    )
    style_keywords: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Visual style keywords",
    )
    color_palette: list[str] = Field(
        default_factory=list,
        max_length=10,
        description="Hex color codes or named colours",
    )
    platform: CoverPlatform = CoverPlatform.AMAZON_KDP
    additional_instructions: str | None = Field(None, max_length=2000)


class CoverVariationRequest(BaseModel):
    """Request body for generating variations of an existing cover."""

    variation_count: int = Field(3, ge=1, le=10)
    variation_type: str = Field(
        "style",
        description="Type of variation: 'style', 'color', 'layout', 'typography'",
    )
    instructions: str | None = Field(None, max_length=2000)


class CompetitorCoverAnalysisRequest(BaseModel):
    """Request body for analysing competitor covers."""

    genre: CoverGenre
    niche_keywords: list[str] = Field(..., min_length=1, max_length=20)
    competitor_image_urls: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="URLs of competitor cover images to analyse",
    )
    max_results: int = Field(10, ge=1, le=50)


# ---------------------------------------------------------------------------
# Response schemas
# ---------------------------------------------------------------------------


class CoverDimensions(BaseModel):
    width_px: int
    height_px: int
    dpi: int = 300
    bleed_px: int = 0


class CoverResponse(BaseModel):
    """Represents a single generated cover."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    book_id: UUID | None = None
    title: str
    subtitle: str | None = None
    author_name: str
    genre: CoverGenre
    status: CoverStatus
    image_url: str | None = None
    thumbnail_url: str | None = None
    prompt_used: str | None = None
    dimensions: CoverDimensions | None = None
    platform: CoverPlatform
    is_active: bool = False
    parent_cover_id: UUID | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class CoverTemplateResponse(BaseModel):
    """A cover template entry."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    genre: CoverGenre
    description: str
    thumbnail_url: str | None = None
    dimensions: CoverDimensions
    font_recommendations: list[str] = Field(default_factory=list)
    layout_guidance: str | None = None
    tags: list[str] = Field(default_factory=list)


class ColorAnalysis(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    hex_code: str
    percentage: float
    name: str | None = None


class CompetitorCoverAnalysis(BaseModel):
    """Result of analysing a single competitor cover."""

    model_config = ConfigDict(from_attributes=True)

    image_url: str | None = None
    dominant_colors: list[ColorAnalysis] = Field(default_factory=list)
    text_placement: str | None = None
    imagery_style: str | None = None
    overall_mood: str | None = None
    font_style: str | None = None
    effectiveness_score: float | None = Field(None, ge=0, le=10)


class CompetitorAnalysisResponse(BaseModel):
    """Aggregated competitor cover analysis."""

    model_config = ConfigDict(from_attributes=True)

    genre: CoverGenre
    niche_keywords: list[str]
    analyses: list[CompetitorCoverAnalysis] = Field(default_factory=list)
    trends: dict[str, Any] = Field(default_factory=dict)
    recommendations: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Editor & Export schemas
# ---------------------------------------------------------------------------


class EditorState(BaseModel):
    """Editor state for a cover design."""

    layers: list[dict[str, Any]] = Field(default_factory=list)
    canvas_dimensions: dict[str, int] | None = None
    active_layer_id: str | None = None
    zoom_level: float = 1.0
    history: list[dict[str, Any]] = Field(default_factory=list)
    custom_data: dict[str, Any] = Field(default_factory=dict)


class UpdateEditorStateRequest(BaseModel):
    """Request to update editor state."""

    editor_state: EditorState


class ExportFormat(str, Enum):
    PNG = "png"
    JPG = "jpg"
    PDF = "pdf"
    PSD = "psd"


class ExportRequest(BaseModel):
    """Request to export a cover design."""

    format: ExportFormat = ExportFormat.PNG
    dpi: int = Field(300, ge=72, le=600)
    include_bleed: bool = False
    color_profile: str | None = Field(None, description="e.g., 'sRGB', 'Adobe RGB'")


class ExportResponse(BaseModel):
    """Response containing export URL and metadata."""

    export_url: str
    format: ExportFormat
    file_size_bytes: int
    dimensions: CoverDimensions
    created_at: datetime


# ---------------------------------------------------------------------------
# AB Testing schemas
# ---------------------------------------------------------------------------


class ABTestStatus(str, Enum):
    ACTIVE = "active"
    ENDED = "ended"
    DRAFT = "draft"


class CreateABTestRequest(BaseModel):
    """Request to create an A/B test between two or more of the org's covers.

    ``cover_ids`` is the native shape (the ``cover_ab_tests`` table stores a
    list). ``cover_a_id``/``cover_b_id`` are accepted for older clients and
    folded into ``cover_ids``.
    """

    name: str = Field(..., min_length=1, max_length=200)
    cover_ids: list[UUID] = Field(default_factory=list, max_length=6)
    cover_a_id: UUID | None = None
    cover_b_id: UUID | None = None

    @model_validator(mode="after")
    def _fold_legacy_ids(self) -> CreateABTestRequest:
        if not self.cover_ids and self.cover_a_id and self.cover_b_id:
            self.cover_ids = [self.cover_a_id, self.cover_b_id]
        if len(self.cover_ids) < 2:
            raise ValueError("an A/B test needs at least two covers")
        if len(set(self.cover_ids)) != len(self.cover_ids):
            raise ValueError("cover_ids must be distinct")
        return self


class ABTestResponse(BaseModel):
    """An A/B test as stored in ``cover_ab_tests``, with its vote total."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    name: str
    cover_ids: list[UUID]
    status: ABTestStatus
    share_token: str
    winner_cover_id: UUID | None = None
    total_votes: int = 0
    ended_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ABTestResultsResponse(BaseModel):
    """A/B test detail: the test, votes per cover, the covers, the winner."""

    test: ABTestResponse
    votes_by_cover: dict[str, int]
    covers: list[CoverResponse]
    winner: CoverResponse | None = None


class VoteRequest(BaseModel):
    """Request to vote on an A/B test.

    ``cover_id`` names the cover voted for. ``choice`` ('a'/'b', the first or
    second cover) is accepted for older clients.
    """

    cover_id: UUID | None = None
    choice: str | None = Field(None, pattern="^(a|b)$", description="Legacy: 'a' or 'b'")
    voter_fingerprint: str | None = Field(
        None, max_length=500, description="Optional fingerprint; one vote per fingerprint per test"
    )

    @model_validator(mode="after")
    def _need_a_choice(self) -> VoteRequest:
        if self.cover_id is None and self.choice is None:
            raise ValueError("cover_id is required")
        return self


class VoteResponse(BaseModel):
    """Response after voting."""

    success: bool
    message: str
    votes_by_cover: dict[str, int]


class PublicVoteCover(BaseModel):
    """What a public voter sees of a cover: nothing internal (no org, prompt)."""

    id: UUID
    title: str
    image_url: str | None = None
    thumbnail_url: str | None = None


class PublicABTestResponse(BaseModel):
    """A/B test as shown on the public vote page (looked up by share token)."""

    name: str
    status: ABTestStatus
    covers: list[PublicVoteCover]


class PublicVoteRequest(BaseModel):
    cover_id: UUID
    voter_fingerprint: str | None = Field(None, max_length=500)


class EndABTestRequest(BaseModel):
    """Request to end an A/B test, optionally declaring the winning cover."""

    winner_cover_id: UUID | None = None


# ---------------------------------------------------------------------------
# Cover update / duplicate / active
# ---------------------------------------------------------------------------


class CoverUpdateRequest(BaseModel):
    """Editable cover metadata. Anything else (org, image URL, status) is not."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(None, min_length=1, max_length=300)
    subtitle: str | None = Field(None, max_length=300)
    author_name: str | None = Field(None, min_length=1, max_length=200)
    genre: CoverGenre | None = None


class DuplicateCoverRequest(BaseModel):
    """Optional overrides for the copy."""

    title: str | None = Field(None, min_length=1, max_length=300)
    author_name: str | None = Field(None, min_length=1, max_length=200)


class SetActiveCoverRequest(BaseModel):
    cover_id: UUID


# ---------------------------------------------------------------------------
# List/Query schemas
# ---------------------------------------------------------------------------


class CoverListSortBy(str, Enum):
    CREATED_AT = "created_at"
    UPDATED_AT = "updated_at"
    TITLE = "title"
    STATUS = "status"


class CoverFormat(str, Enum):
    ALL = "all"
    EBOOK = "ebook"
    PRINT = "print"
    AUDIOBOOK = "audiobook"


# ---------------------------------------------------------------------------
# Generation Job schemas
# ---------------------------------------------------------------------------


class GenerationJobStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class GenerationJobResponse(BaseModel):
    """Response for async cover generation job."""

    job_id: str
    status: GenerationJobStatus
    progress: int = Field(0, ge=0, le=100)
    cover_id: UUID | None = None
    error_message: str | None = None
    created_at: datetime
    completed_at: datetime | None = None
