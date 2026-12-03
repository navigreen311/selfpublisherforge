"""Pydantic v2 schemas for Review Intelligence module."""

from datetime import datetime
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

# --- Enums ---


class SentimentLabel(str, Enum):
    POSITIVE = "positive"
    NEGATIVE = "negative"
    NEUTRAL = "neutral"
    MIXED = "mixed"


class AlertType(str, Enum):
    NEGATIVE_SPIKE = "negative_spike"
    VELOCITY_DROP = "velocity_drop"
    RATING_DECLINE = "rating_decline"
    COMPETITOR_SURGE = "competitor_surge"


class AlertSeverity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class VelocityPeriod(str, Enum):
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"


class VelocityTrend(str, Enum):
    RISING = "rising"
    STABLE = "stable"
    DECLINING = "declining"


class ReviewSource(str, Enum):
    AMAZON = "amazon"
    GOODREADS = "goodreads"
    BOOKBUB = "bookbub"
    APPLE_BOOKS = "apple_books"
    BARNES_NOBLE = "barnes_noble"
    KOBO = "kobo"
    OTHER = "other"


# --- Review Schemas ---


class ReviewBase(BaseModel):
    book_id: UUID
    source: ReviewSource
    source_review_id: str | None = None
    reviewer_name: str | None = None
    reviewer_profile_url: str | None = None
    star_rating: float = Field(..., ge=0.0, le=5.0)
    title: str | None = None
    body: str | None = None
    review_date: datetime | None = None
    verified_purchase: bool = False
    helpful_count: int = 0
    is_competitor: bool = False


class ReviewRead(ReviewBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    sentiment: SentimentLabel | None = None
    sentiment_score: float | None = None
    themes: dict | None = None
    analyzed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ReviewListParams(BaseModel):
    cursor: str | None = None
    limit: int = Field(default=20, ge=1, le=100)
    source: ReviewSource | None = None
    min_rating: float | None = Field(default=None, ge=0.0, le=5.0)
    max_rating: float | None = Field(default=None, ge=0.0, le=5.0)
    sentiment: SentimentLabel | None = None
    is_competitor: bool | None = None
    book_id: UUID | None = None
    sort_by: str = "review_date"
    sort_dir: str = "desc"


# --- Sentiment Schemas ---


class ThemeItem(BaseModel):
    theme: str
    count: int
    sentiment: SentimentLabel
    example_quotes: list[str] = []


class SentimentBreakdown(BaseModel):
    positive_count: int
    neutral_count: int
    negative_count: int
    mixed_count: int
    total_count: int
    positive_pct: float
    neutral_pct: float
    negative_pct: float
    mixed_pct: float
    avg_sentiment_score: float
    themes: list[ThemeItem] = []


class SentimentAnalysisResult(BaseModel):
    sentiment: SentimentLabel
    score: float = Field(..., ge=-1.0, le=1.0)
    themes: list[str] = []
    key_phrases: list[str] = []
    complaints: list[str] = []
    praise: list[str] = []


class BatchAnalysisRequest(BaseModel):
    review_ids: list[UUID] | None = None
    book_id: UUID | None = None
    limit: int = Field(default=50, ge=1, le=200)


class BatchAnalysisResponse(BaseModel):
    total_analyzed: int
    sentiment_breakdown: SentimentBreakdown
    top_themes: list[ThemeItem] = []
    top_complaints: list[str] = []
    top_praise: list[str] = []
    actionable_insights: list[str] = []


# --- Velocity Schemas ---


class VelocityDataPoint(BaseModel):
    period_start: datetime
    period_end: datetime
    review_count: int
    avg_rating: float | None = None
    positive_count: int = 0
    neutral_count: int = 0
    negative_count: int = 0


class VelocityReport(BaseModel):
    book_id: UUID
    period: VelocityPeriod
    data_points: list[VelocityDataPoint] = []
    current_rate: float  # reviews per period
    previous_rate: float  # reviews per previous period
    change_pct: float  # percentage change
    trend: VelocityTrend
    anomalies: list[dict] = []


# --- Alert Schemas ---


class ReviewAlertRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    book_id: UUID
    alert_type: AlertType
    severity: AlertSeverity
    title: str
    description: str
    data: dict | None = None
    is_acknowledged: bool
    acknowledged_at: datetime | None = None
    acknowledged_by: UUID | None = None
    created_at: datetime
    updated_at: datetime


class AlertAcknowledgeRequest(BaseModel):
    notes: str | None = None


class AlertListParams(BaseModel):
    cursor: str | None = None
    limit: int = Field(default=20, ge=1, le=100)
    alert_type: AlertType | None = None
    severity: AlertSeverity | None = None
    is_acknowledged: bool | None = False
    book_id: UUID | None = None


# --- Reputation Schemas ---


class ReputationScoreRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    book_id: UUID
    overall_score: float
    avg_rating: float
    total_reviews: int
    sentiment_ratio: float
    velocity_trend: VelocityTrend
    health_grade: str
    details: dict | None = None
    last_calculated_at: datetime
    created_at: datetime
    updated_at: datetime


class ReputationHealthMetrics(BaseModel):
    book_id: UUID
    overall_score: float = Field(..., ge=0.0, le=100.0)
    avg_rating: float
    total_reviews: int
    sentiment_ratio: float
    velocity_trend: VelocityTrend
    health_grade: str
    rating_distribution: dict[str, int] = {}
    recent_trend: str = ""
    recommendations: list[str] = []


# --- Review Acquisition Schemas ---


class AcquisitionTipsRequest(BaseModel):
    book_id: UUID
    current_review_count: int | None = None
    genre: str | None = None
    target_audience: str | None = None
    budget: str | None = None  # low, medium, high


class AcquisitionTip(BaseModel):
    category: str  # e.g. "email outreach", "social media", "ARC teams"
    tip: str
    effort_level: str  # low, medium, high
    expected_impact: str  # low, medium, high
    details: str = ""


class AcquisitionTipsResponse(BaseModel):
    book_id: UUID
    tips: list[AcquisitionTip] = []
    estimated_review_potential: int = 0
    summary: str = ""


# --- P-07: manual ingestion, triage, widgets, rules, computed views ---


class ReviewCreate(BaseModel):
    """A review entered by hand. There is no store API behind this module:
    reviews come in through this endpoint or the CSV import."""

    book_id: UUID
    source: ReviewSource = ReviewSource.OTHER
    source_review_id: str | None = Field(default=None, max_length=255)
    reviewer_name: str | None = Field(default=None, max_length=255)
    star_rating: float = Field(..., ge=0.0, le=5.0)
    title: str | None = Field(default=None, max_length=500)
    body: str | None = Field(default=None, max_length=20000)
    review_date: datetime | None = None
    verified_purchase: bool = False
    is_competitor: bool = False


class ReviewImportRequest(BaseModel):
    """Paste/CSV import. First line is a header; ``rating`` is required,
    optional columns: title, body, reviewer_name, review_date (ISO 8601),
    verified_purchase (true/false/yes/no/1/0), source_review_id."""

    book_id: UUID
    source: ReviewSource = ReviewSource.OTHER
    is_competitor: bool = False
    csv_text: str = Field(..., min_length=1, max_length=1_000_000)


class ReviewImportError(BaseModel):
    row: int
    error: str


class ReviewImportResult(BaseModel):
    imported: int
    skipped_duplicates: int
    errors: list[ReviewImportError] = []


class ReviewUpdate(BaseModel):
    read: bool | None = None
    flagged: bool | None = None
    flag_notes: str | None = Field(default=None, max_length=2000)
    widget_published: bool | None = None


class ReviewTriageRead(ReviewRead):
    is_read: bool = False
    is_flagged: bool = False
    flag_notes: str | None = None
    widget_published: bool = False


class ReviewStats(BaseModel):
    total: int
    analyzed_count: int
    avg_rating: float | None
    this_month: int
    last_month: int
    this_month_change_pct: float | None
    sentiment_score: int | None
    velocity: float
    needs_attention: int
    book_count: int
    rating_distribution: dict[str, int]


class SentimentTrendPoint(BaseModel):
    date: str
    review_count: int
    avg_rating: float | None
    sentiment_score: int | None


class SentimentTrendResponse(BaseModel):
    period: str
    data: list[SentimentTrendPoint]


class InsightTheme(BaseModel):
    theme: str
    count: int
    sentiment: SentimentLabel


class KeywordCloudItem(BaseModel):
    text: str
    value: int
    sentiment: SentimentLabel


class WeeklyCount(BaseModel):
    week: str
    count: int


class ReviewInsightsResponse(BaseModel):
    total_reviews: int
    analyzed_count: int
    positive_themes: list[InsightTheme]
    negative_themes: list[InsightTheme]
    keyword_cloud: list[KeywordCloudItem]
    action_items: list[str]
    velocity_data: list[WeeklyCount]
    computed_at: datetime


class InsightSummaryRequest(BaseModel):
    book_id: UUID | None = None


class InsightSummaryResponse(BaseModel):
    summary: str
    review_count: int
    computed_at: datetime


class BookReviewSummary(BaseModel):
    book_id: UUID
    title: str | None
    rating: float
    review_count: int
    sentiment_score: int | None
    velocity: float
    this_month: int
    positive_themes: list[str]
    negative_themes: list[str]
    positive_pct: float | None


class BackMatterRequest(BaseModel):
    current_text: str = Field(..., min_length=1, max_length=5000)
    book_id: UUID | None = None


class BackMatterResponse(BaseModel):
    score: int = Field(..., ge=0, le=100)
    improved_text: str
    tips: list[str]


class EmailSequenceRequest(BaseModel):
    book_id: UUID
    timing: list[int] = Field(default_factory=lambda: [3, 7, 14], min_length=1, max_length=6)


class EmailSequenceEmail(BaseModel):
    subject: str
    body: str
    send_day: int


class EmailSequenceResponse(BaseModel):
    emails: list[EmailSequenceEmail]


class ARCCampaignCreateRequest(BaseModel):
    book_id: UUID
    name: str = Field(..., min_length=1, max_length=500)
    deadline: datetime | None = None


class ARCRecipientView(BaseModel):
    name: str
    email: str
    sent_at: datetime | None
    reviewed: bool


class ARCCampaignView(BaseModel):
    id: UUID
    book_id: UUID
    name: str
    status: str
    copies_sent: int
    reviews_received: int
    deadline: datetime | None
    recipients: list[ARCRecipientView]
    created_at: datetime


ALERT_RULE_CONFIG_KEYS = {
    "negative_spike_pct",
    "velocity_drop_pct",
    "rating_decline_threshold",
    "competitor_surge_pct",
    "min_reviews_for_alert",
}


class AlertRuleCreate(BaseModel):
    alert_type: AlertType
    book_id: UUID | None = None
    config: dict[str, float] = Field(default_factory=dict)
    delivery_channels: list[str] = Field(default_factory=lambda: ["in_app"])
    active: bool = True


class AlertRuleUpdate(BaseModel):
    config: dict[str, float] | None = None
    delivery_channels: list[str] | None = None
    active: bool | None = None


class AlertRuleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    alert_type: AlertType
    book_id: UUID | None
    book_title: str | None = None
    config: dict | None
    delivery_channels: list[str] | None
    active: bool
    created_at: datetime


class AlertNotification(BaseModel):
    id: UUID
    alert_type: str
    title: str
    message: str
    book_id: UUID
    book_title: str | None
    severity: str
    read: bool
    created_at: datetime


class WidgetCreate(BaseModel):
    book_id: UUID
    title: str | None = Field(default=None, max_length=200)
    max_reviews: int = Field(default=10, ge=1, le=50)
    show_reviewer_name: bool = True
    enabled: bool = True


class WidgetUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    max_reviews: int | None = Field(default=None, ge=1, le=50)
    show_reviewer_name: bool | None = None
    enabled: bool | None = None
    rotate_token: bool = False


class WidgetRead(BaseModel):
    id: UUID
    book_id: UUID
    book_title: str | None
    public_token: str
    enabled: bool
    title: str | None
    max_reviews: int
    show_reviewer_name: bool
    published_review_count: int
    script_path: str
    data_path: str
    created_at: datetime
