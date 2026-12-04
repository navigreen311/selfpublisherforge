/**
 * TypeScript types for Review Intelligence module.
 * Aligned with backend schemas from backend/app/modules/review_intelligence/schemas.py
 */

export enum SentimentLabel {
  POSITIVE = "positive",
  NEGATIVE = "negative",
  NEUTRAL = "neutral",
  MIXED = "mixed",
}

export enum AlertType {
  NEGATIVE_SPIKE = "negative_spike",
  VELOCITY_DROP = "velocity_drop",
  RATING_DECLINE = "rating_decline",
  COMPETITOR_SURGE = "competitor_surge",
}

export enum AlertSeverity {
  LOW = "low",
  MEDIUM = "medium",
  HIGH = "high",
  CRITICAL = "critical",
}

export enum VelocityPeriod {
  DAILY = "daily",
  WEEKLY = "weekly",
  MONTHLY = "monthly",
}

export enum VelocityTrend {
  RISING = "rising",
  STABLE = "stable",
  DECLINING = "declining",
}

export enum ReviewSource {
  AMAZON = "amazon",
  GOODREADS = "goodreads",
  BOOKBUB = "bookbub",
  APPLE_BOOKS = "apple_books",
  BARNES_NOBLE = "barnes_noble",
  KOBO = "kobo",
  OTHER = "other",
}

export interface Review {
  id: string;
  org_id: string;
  book_id: string;
  source: ReviewSource;
  source_review_id: string | null;
  reviewer_name: string | null;
  reviewer_profile_url: string | null;
  star_rating: number;
  title: string | null;
  body: string | null;
  review_date: string | null;
  verified_purchase: boolean;
  helpful_count: number;
  is_competitor: boolean;
  sentiment: SentimentLabel | null;
  sentiment_score: number | null;
  themes: Record<string, unknown> | null;
  analyzed_at: string | null;
  created_at: string;
  updated_at: string;
  // Author-side triage (P-07). Present on every review the API returns.
  is_read?: boolean;
  is_flagged?: boolean;
  flag_notes?: string | null;
  /** Shown on the book's public widget (only when the book has an enabled widget). */
  widget_published?: boolean;
}

export interface ThemeItem {
  theme: string;
  count: number;
  sentiment: SentimentLabel;
  example_quotes: string[];
}

export interface SentimentBreakdown {
  positive_count: number;
  neutral_count: number;
  negative_count: number;
  mixed_count: number;
  total_count: number;
  positive_pct: number;
  neutral_pct: number;
  negative_pct: number;
  mixed_pct: number;
  avg_sentiment_score: number;
  themes: ThemeItem[];
}

export interface VelocityDataPoint {
  period_start: string;
  period_end: string;
  review_count: number;
  avg_rating: number | null;
  positive_count: number;
  neutral_count: number;
  negative_count: number;
}

export interface VelocityReport {
  book_id: string;
  period: VelocityPeriod;
  data_points: VelocityDataPoint[];
  current_rate: number;
  previous_rate: number;
  change_pct: number;
  trend: VelocityTrend;
  anomalies: Record<string, unknown>[];
}

export interface ReviewAlert {
  id: string;
  org_id: string;
  book_id: string;
  alert_type: AlertType;
  severity: AlertSeverity;
  title: string;
  description: string;
  data: Record<string, unknown> | null;
  is_acknowledged: boolean;
  acknowledged_at: string | null;
  acknowledged_by: string | null;
  created_at: string;
  updated_at: string;
}

export interface ReputationHealthMetrics {
  book_id: string;
  overall_score: number;
  avg_rating: number;
  total_reviews: number;
  sentiment_ratio: number;
  velocity_trend: VelocityTrend;
  health_grade: string;
  rating_distribution: Record<string, number>;
  recent_trend: string;
  recommendations: string[];
}

export interface PaginatedResponse<T> {
  items: T[];
  next_cursor: string | null;
  has_more: boolean;
  total_count: number | null;
}

export interface ReviewListParams {
  cursor?: string;
  limit?: number;
  sentiment?: SentimentLabel;
  min_rating?: number;
  max_rating?: number;
  sort_by?: string;
  sort_dir?: string;
  book_id?: string;
}

export interface AlertListParams {
  cursor?: string;
  limit?: number;
  alert_type?: AlertType;
  severity?: AlertSeverity;
  is_acknowledged?: boolean;
  book_id?: string;
}

// ---------------------------------------------------------------------------
// Computed views (P-07). Everything is derived from the org's stored reviews;
// sentiment fields are null until reviews have been analysed.
// ---------------------------------------------------------------------------

export interface ReviewStats {
  total: number;
  analyzed_count: number;
  avg_rating: number | null;
  this_month: number;
  last_month: number;
  /** null when last month had no reviews (no baseline to compare with). */
  this_month_change_pct: number | null;
  /** 0-100, null when no review has been analysed. */
  sentiment_score: number | null;
  /** Reviews per week over the last four weeks. */
  velocity: number;
  needs_attention: number;
  book_count: number;
  rating_distribution: Record<string, number>;
}

export interface SentimentTrendPoint {
  /** YYYY-MM */
  date: string;
  review_count: number;
  avg_rating: number | null;
  sentiment_score: number | null;
}

export type TrendPeriod = "3m" | "6m" | "12m" | "all";

export interface SentimentTrendResponse {
  period: TrendPeriod;
  data: SentimentTrendPoint[];
}

export interface InsightTheme {
  theme: string;
  count: number;
  sentiment: "positive" | "negative" | "neutral";
}

export interface KeywordCloudItem {
  text: string;
  value: number;
  sentiment: "positive" | "negative" | "neutral";
}

export interface ReviewInsightsResponse {
  total_reviews: number;
  analyzed_count: number;
  positive_themes: InsightTheme[];
  negative_themes: InsightTheme[];
  keyword_cloud: KeywordCloudItem[];
  action_items: string[];
  velocity_data: { week: string; count: number }[];
  computed_at: string;
}

export interface InsightSummaryResponse {
  summary: string;
  review_count: number;
  computed_at: string;
}

export interface BatchAnalysisResponse {
  total_analyzed: number;
  sentiment_breakdown: SentimentBreakdown;
  top_themes: ThemeItem[];
  top_complaints: string[];
  top_praise: string[];
  actionable_insights: string[];
}

// ---------------------------------------------------------------------------
// Ingestion (manual entry + CSV paste: there is no store API behind reviews)
// ---------------------------------------------------------------------------

export interface CreateReviewRequest {
  book_id: string;
  source?: ReviewSource;
  star_rating: number;
  title?: string;
  body?: string;
  reviewer_name?: string;
  review_date?: string;
  verified_purchase?: boolean;
  is_competitor?: boolean;
  source_review_id?: string;
}

export interface ImportReviewsRequest {
  book_id: string;
  source?: ReviewSource;
  is_competitor?: boolean;
  csv_text: string;
}

export interface ImportReviewsResult {
  imported: number;
  skipped_duplicates: number;
  errors: { row: number; error: string }[];
}

// ---------------------------------------------------------------------------
// Acquisition
// ---------------------------------------------------------------------------

export interface BackMatterOptimizeResponse {
  score: number;
  improved_text: string;
  tips: string[];
}

export interface ARCCampaign {
  id: string;
  book_id: string;
  name: string;
  status: "draft" | "active" | "completed";
  copies_sent: number;
  reviews_received: number;
  deadline: string | null;
  recipients: { email: string; name: string; sent_at: string | null; reviewed: boolean }[];
  created_at: string;
}

export interface EmailSequenceEmail {
  subject: string;
  body: string;
  send_day: number;
}

export interface EmailSequenceResponse {
  emails: EmailSequenceEmail[];
}

// ---------------------------------------------------------------------------
// Per-book summary (Your Books tab)
// ---------------------------------------------------------------------------

export interface BookReviewSummary {
  book_id: string;
  title: string | null;
  rating: number;
  review_count: number;
  sentiment_score: number | null;
  velocity: number;
  this_month: number;
  positive_themes: string[];
  negative_themes: string[];
  positive_pct: number | null;
}

// ---------------------------------------------------------------------------
// Alerts: fired alerts (history) and the rules that decide which checks run
// ---------------------------------------------------------------------------

export interface AlertNotification {
  id: string;
  alert_type: string;
  title: string;
  message: string;
  book_id: string;
  book_title: string | null;
  severity: string;
  read: boolean;
  created_at: string;
}

export interface ReviewAlertRule {
  id: string;
  alert_type: AlertType;
  book_id: string | null;
  book_title: string | null;
  config: Record<string, number> | null;
  delivery_channels: string[] | null;
  active: boolean;
  created_at: string;
}

export interface CreateAlertRuleRequest {
  alert_type: AlertType;
  book_id?: string;
  config?: Record<string, number>;
  active?: boolean;
}

// ---------------------------------------------------------------------------
// Embeddable widget (author side)
// ---------------------------------------------------------------------------

export interface ReviewWidget {
  id: string;
  book_id: string;
  book_title: string | null;
  public_token: string;
  enabled: boolean;
  title: string | null;
  max_reviews: number;
  show_reviewer_name: boolean;
  published_review_count: number;
  /** Path of the public script, relative to the API origin. */
  script_path: string;
  data_path: string;
  created_at: string;
}

export interface CreateWidgetRequest {
  book_id: string;
  title?: string;
  max_reviews?: number;
  show_reviewer_name?: boolean;
  enabled?: boolean;
}

export interface UpdateWidgetRequest {
  title?: string | null;
  max_reviews?: number;
  show_reviewer_name?: boolean;
  enabled?: boolean;
  rotate_token?: boolean;
}
