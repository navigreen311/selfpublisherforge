"use client";

import { useState } from "react";
import { cn } from "@/lib/utils";
import { useTranslations } from "@/hooks/use-translations";
import { Skeleton } from "@/components/ui/skeleton";
import {
  useReviewStats,
  useSentimentTrend,
  useBookReviewSummaries,
  useReviews,
  useReviewInsights,
  useRefreshInsights,
  useInsightSummary,
  useAlertNotifications,
  useAlertRules,
  useCreateAlertRule,
  useUpdateAlertRule,
  useDeleteAlertRule,
  useAcknowledgeAlert,
  useMarkReviewRead,
  useFlagReview,
  usePublishReviewToWidget,
} from "@/modules/reviews/hooks";
import type { ReviewListParams, SentimentLabel, TrendPeriod } from "@/modules/reviews/hooks";
import { reviewApiErrorMessage } from "@/modules/reviews/errors";
import { useBooks } from "@/modules/writing/hooks";
import { ImportReviews } from "@/components/review-intelligence/ImportReviews";
import { SentimentTrendChart } from "@/components/review-intelligence/SentimentTrendChart";
import { RatingDistribution } from "@/components/review-intelligence/RatingDistribution";
import { BookReviewCards } from "@/components/review-intelligence/BookReviewCards";
import { ReviewFeed } from "@/components/review-intelligence/ReviewFeed";
import { ReviewInsights } from "@/components/review-intelligence/ReviewInsights";
import { ReviewAcquisition } from "@/components/review-intelligence/ReviewAcquisition";
import { ReviewAlertsTab } from "@/components/review-intelligence/ReviewAlertsTab";
import { Star, ArrowUp, ArrowDown } from "lucide-react";

// ---------------------------------------------------------------------------
// Tab definitions
// ---------------------------------------------------------------------------

type TabKey = "books" | "feed" | "insights" | "acquisition" | "alerts";

const TABS: { key: TabKey; labelKey: string }[] = [
  { key: "books", labelKey: "tabs.yourBooks" },
  { key: "feed", labelKey: "tabs.reviewFeed" },
  { key: "insights", labelKey: "tabs.insights" },
  { key: "acquisition", labelKey: "tabs.acquisition" },
  { key: "alerts", labelKey: "tabs.alerts" },
];

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function getSentimentColor(score: number): string {
  if (score >= 70) return "text-green-600";
  if (score >= 40) return "text-yellow-600";
  return "text-red-600";
}

function renderStars(rating: number) {
  const fullStars = Math.floor(rating);
  const hasHalfStar = rating % 1 >= 0.25;
  const emptyStars = 5 - fullStars - (hasHalfStar ? 1 : 0);

  return (
    <div className="flex items-center gap-0.5">
      {[...Array(fullStars)].map((_, i) => (
        <Star key={`f-${i}`} className="h-4 w-4 fill-yellow-400 text-yellow-400" />
      ))}
      {hasHalfStar && (
        <Star className="h-4 w-4 fill-yellow-400/50 text-yellow-400" />
      )}
      {[...Array(emptyStars)].map((_, i) => (
        <Star key={`e-${i}`} className="h-4 w-4 text-gray-300" />
      ))}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Stat Card Shell
// ---------------------------------------------------------------------------

function StatCard({
  children,
  isLoading,
}: {
  children: React.ReactNode;
  isLoading?: boolean;
}) {
  if (isLoading) {
    return (
      <div className="rounded-lg border bg-card p-5 shadow-sm space-y-2">
        <Skeleton className="h-4 w-24" />
        <Skeleton className="h-8 w-20 mt-1" />
        <Skeleton className="h-3 w-32 mt-1" />
      </div>
    );
  }

  return (
    <div className="rounded-lg border bg-card p-5 shadow-sm">{children}</div>
  );
}

// ---------------------------------------------------------------------------
// Main Page
// ---------------------------------------------------------------------------

export default function ReviewsPage() {
  const t = useTranslations("reviews");
  const [activeTab, setActiveTab] = useState<TabKey>("books");

  // Feed tab state
  const [feedBookFilter, setFeedBookFilter] = useState("all");
  const [feedRatingFilter, setFeedRatingFilter] = useState<number | null>(null);
  const [feedSentimentFilter, setFeedSentimentFilter] = useState<string | null>(null);
  const [feedSortBy, setFeedSortBy] = useState("newest");
  const [feedCursor, setFeedCursor] = useState<string | undefined>(undefined);

  // Chart state
  const [trendPeriod, setTrendPeriod] = useState<TrendPeriod>("6m");
  const [trendBookFilter, setTrendBookFilter] = useState("all");

  // Acquisition tab: the book the tools act on
  const [acquisitionBook, setAcquisitionBook] = useState<string | undefined>(undefined);

  // Build review list params from feed state
  const reviewListParams: ReviewListParams = {
    limit: 20,
    cursor: feedCursor,
    sentiment: feedSentimentFilter ? (feedSentimentFilter as SentimentLabel) : undefined,
    min_rating: feedRatingFilter ?? undefined,
    book_id: feedBookFilter === "all" ? undefined : feedBookFilter,
    sort_by: feedSortBy === "highest" || feedSortBy === "lowest" ? "star_rating" : "review_date",
    sort_dir: feedSortBy === "oldest" || feedSortBy === "highest" ? "asc" : "desc",
  };

  // ---- Data hooks ----
  const { data: stats, isLoading: statsLoading } = useReviewStats();
  const { data: sentimentTrend, isLoading: trendLoading } = useSentimentTrend(
    trendBookFilter === "all" ? undefined : trendBookFilter,
    trendPeriod,
  );
  const { data: bookSummaries, isLoading: booksLoading } = useBookReviewSummaries();
  const { data: reviewsData, isLoading: reviewsLoading } = useReviews(reviewListParams);
  const { data: insightsData, isLoading: insightsLoading } = useReviewInsights();
  const refreshInsights = useRefreshInsights();
  const insightSummary = useInsightSummary();
  const { data: alertRules, isLoading: rulesLoading } = useAlertRules();
  const { data: alertNotifications } = useAlertNotifications();
  const createRule = useCreateAlertRule();
  const updateRule = useUpdateAlertRule();
  const deleteRule = useDeleteAlertRule();
  const acknowledgeAlert = useAcknowledgeAlert();
  const markReadMutation = useMarkReviewRead();
  const flagMutation = useFlagReview();
  const publishMutation = usePublishReviewToWidget();
  const { data: allBooks } = useBooks();

  // Every book of the org (for import, filters, widgets, alert scope).
  const books = (allBooks ?? []).map((b) => ({ book_id: b.id, title: b.title }));

  // ---- Stat values. Null means "no data" and is shown as a dash, not 0. ----
  const total = stats?.total ?? 0;
  const avgRating = stats?.avg_rating ?? null;
  const thisMonth = stats?.this_month ?? 0;
  const thisMonthChangePct = stats?.this_month_change_pct ?? null;
  const sentimentScore = stats?.sentiment_score ?? null;
  const velocity = stats?.velocity ?? 0;
  const needsAttention = stats?.needs_attention ?? 0;
  const bookCount = stats?.book_count ?? 0;
  const ratingDistribution = stats?.rating_distribution ?? {};
  const ruleError =
    createRule.error ?? updateRule.error ?? deleteRule.error ?? acknowledgeAlert.error;

  function exportInsights() {
    if (!insightsData) return;
    const blob = new Blob([JSON.stringify(insightsData, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `review-insights-${insightsData.computed_at.slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
  }

  // ---- Render active tab content ----
  function renderTabContent() {
    switch (activeTab) {
      case "books":
        return (
          <div className="space-y-6">
            <ImportReviews books={(allBooks ?? []).map((b) => ({ id: b.id, title: b.title }))} />
            <BookReviewCards
              books={bookSummaries ?? []}
              isLoading={booksLoading}
              onViewReviews={(bookId) => {
                setFeedBookFilter(bookId);
                setActiveTab("feed");
              }}
              onRunAnalysis={(bookId) => refreshInsights.mutate({ book_id: bookId })}
              onAcquisition={(bookId) => {
                setAcquisitionBook(bookId);
                setActiveTab("acquisition");
              }}
            />
          </div>
        );

      case "feed":
        return (
          <ReviewFeed
            reviews={reviewsData?.items ?? []}
            total={reviewsData?.total_count ?? 0}
            hasMore={reviewsData?.has_more ?? false}
            onLoadMore={() => {
              if (reviewsData?.next_cursor) {
                setFeedCursor(reviewsData.next_cursor);
              }
            }}
            onMarkRead={(reviewId, read) => markReadMutation.mutate({ reviewId, read })}
            onFlag={(reviewId, flagged) => flagMutation.mutate({ reviewId, flagged })}
            onToggleWidget={(reviewId, published) => publishMutation.mutate({ reviewId, published })}
            books={books}
            bookFilter={feedBookFilter}
            onBookFilterChange={setFeedBookFilter}
            ratingFilter={feedRatingFilter}
            onRatingFilterChange={setFeedRatingFilter}
            sentimentFilter={feedSentimentFilter}
            onSentimentFilterChange={setFeedSentimentFilter}
            sortBy={feedSortBy}
            onSortChange={setFeedSortBy}
            isLoading={reviewsLoading}
          />
        );

      case "insights":
        return (
          <ReviewInsights
            insights={insightsData}
            isLoading={insightsLoading}
            onRefresh={() => refreshInsights.mutate({})}
            onExport={exportInsights}
            onSummarize={() => insightSummary.mutate({})}
            summary={insightSummary.data?.summary ?? null}
            summaryError={
              insightSummary.isError
                ? reviewApiErrorMessage(insightSummary.error, t("insights.summaryUnavailable"))
                : null
            }
            isSummarizing={insightSummary.isPending}
            isRefreshing={refreshInsights.isPending}
          />
        );

      case "acquisition":
        return (
          <ReviewAcquisition
            books={books}
            bookId={acquisitionBook}
            onBookChange={setAcquisitionBook}
          />
        );

      case "alerts":
        return (
          <ReviewAlertsTab
            rules={alertRules ?? []}
            notifications={alertNotifications ?? []}
            books={books}
            onCreateRule={(alertType, bookId) =>
              createRule.mutate({ alert_type: alertType, book_id: bookId })
            }
            onToggleRule={(id, active) => updateRule.mutate({ id, updates: { active } })}
            onDeleteRule={(id) => deleteRule.mutate(id)}
            onAcknowledge={(alertId) => acknowledgeAlert.mutate({ alertId })}
            error={ruleError ? reviewApiErrorMessage(ruleError, t("alerts.error")) : null}
            isLoading={rulesLoading}
          />
        );

      default:
        return null;
    }
  }

  return (
    <div className="space-y-6">
      {/* ------------------------------------------------------------------ */}
      {/* Page Header                                                         */}
      {/* ------------------------------------------------------------------ */}
      <div>
        <h1 className="text-2xl font-bold text-foreground">
          {t("title")}
        </h1>
        <p className="mt-1 text-sm text-muted-foreground">
          {t("subtitle")}
        </p>
      </div>

      {/* ------------------------------------------------------------------ */}
      {/* Row 1: Stat Cards                                                   */}
      {/* ------------------------------------------------------------------ */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-4">
        {/* Total Reviews */}
        <StatCard isLoading={statsLoading}>
          <p className="text-sm font-medium text-muted-foreground">
            {t("stats.totalReviews")}
          </p>
          <p className="mt-1 text-2xl font-bold text-foreground">
            {total.toLocaleString()}
          </p>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {bookCount} {bookCount === 1 ? "book" : "books"}
          </p>
        </StatCard>

        {/* Avg Rating */}
        <StatCard isLoading={statsLoading}>
          <p className="text-sm font-medium text-muted-foreground">
            {t("stats.avgRating")}
          </p>
          <p className="mt-1 text-2xl font-bold text-foreground">
            {avgRating === null ? "—" : avgRating.toFixed(1)}
          </p>
          {avgRating !== null && <div className="mt-0.5">{renderStars(avgRating)}</div>}
        </StatCard>

        {/* This Month */}
        <StatCard isLoading={statsLoading}>
          <p className="text-sm font-medium text-muted-foreground">
            {t("stats.thisMonth")}
          </p>
          <p className="mt-1 text-2xl font-bold text-foreground">
            {thisMonth.toLocaleString()}
          </p>
          {thisMonthChangePct === null ? (
            <p className="mt-0.5 text-xs text-muted-foreground">{t("stats.noLastMonth")}</p>
          ) : (
            <div className="mt-0.5 flex items-center gap-1 text-xs">
              {thisMonthChangePct >= 0 ? (
                <ArrowUp className="h-3 w-3 text-green-600" />
              ) : (
                <ArrowDown className="h-3 w-3 text-red-600" />
              )}
              <span className={thisMonthChangePct >= 0 ? "text-green-600" : "text-red-600"}>
                {t("stats.vsLastMonth", { pct: Math.abs(thisMonthChangePct).toFixed(1) })}
              </span>
            </div>
          )}
        </StatCard>

        {/* Sentiment Score (analysed reviews only) */}
        <StatCard isLoading={statsLoading}>
          <p className="text-sm font-medium text-muted-foreground">
            {t("stats.sentimentScore")}
          </p>
          {sentimentScore === null ? (
            <>
              <p className="mt-1 text-2xl font-bold text-muted-foreground">{"—"}</p>
              <p className="mt-0.5 text-xs text-muted-foreground">{t("stats.notAnalysed")}</p>
            </>
          ) : (
            <>
              <p className={cn("mt-1 text-2xl font-bold", getSentimentColor(sentimentScore))}>
                {sentimentScore}
              </p>
              <div className="mt-0.5 flex items-center gap-1">
                <div
                  className={cn(
                    "h-2 w-2 rounded-full",
                    sentimentScore >= 70
                      ? "bg-green-500"
                      : sentimentScore >= 40
                        ? "bg-yellow-500"
                        : "bg-red-500",
                  )}
                />
                <span className={cn("text-xs font-medium", getSentimentColor(sentimentScore))}>
                  {sentimentScore >= 70
                    ? t("stats.good")
                    : sentimentScore >= 40
                      ? t("stats.fair")
                      : t("stats.poor")}
                </span>
              </div>
            </>
          )}
        </StatCard>

        {/* Review Velocity */}
        <StatCard isLoading={statsLoading}>
          <p className="text-sm font-medium text-muted-foreground">
            {t("stats.reviewVelocity")}
          </p>
          <p className="mt-1 text-2xl font-bold text-foreground">
            {velocity.toFixed(1)}
          </p>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {t("stats.perWeekLast4")}
          </p>
        </StatCard>

        {/* Needs Attention */}
        <StatCard isLoading={statsLoading}>
          <p className="text-sm font-medium text-muted-foreground">
            {t("stats.needsAttention")}
          </p>
          <p
            className={cn(
              "mt-1 text-2xl font-bold",
              needsAttention > 0 ? "text-red-600" : "text-foreground",
            )}
          >
            {needsAttention}
          </p>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {t("stats.lowRatedReviews")}
          </p>
        </StatCard>
      </div>

      {/* ------------------------------------------------------------------ */}
      {/* Row 2: Charts                                                       */}
      {/* ------------------------------------------------------------------ */}
      <div className="grid grid-cols-1 lg:grid-cols-5 gap-4">
        {/* Sentiment Trend Chart - 60% (3 of 5 cols) */}
        <div className="lg:col-span-3">
          {trendLoading ? (
            <div className="rounded-lg border bg-card p-6 shadow-sm">
              <Skeleton className="h-5 w-40 mb-4" />
              <Skeleton className="h-[300px] w-full" />
            </div>
          ) : (
            <SentimentTrendChart
              data={sentimentTrend?.data}
              books={books}
              bookFilter={trendBookFilter}
              onBookFilterChange={setTrendBookFilter}
              period={trendPeriod}
              onPeriodChange={setTrendPeriod}
            />
          )}
        </div>

        {/* Rating Distribution - 40% (2 of 5 cols) */}
        <div className="lg:col-span-2">
          {statsLoading ? (
            <div className="rounded-lg border bg-card p-6 shadow-sm">
              <Skeleton className="h-5 w-40 mb-4" />
              <div className="space-y-3">
                {[5, 4, 3, 2, 1].map((i) => (
                  <Skeleton key={i} className="h-5 w-full" />
                ))}
              </div>
            </div>
          ) : (
            <RatingDistribution
              distribution={ratingDistribution}
              total={total}
            />
          )}
        </div>
      </div>

      {/* ------------------------------------------------------------------ */}
      {/* Tab Bar                                                             */}
      {/* ------------------------------------------------------------------ */}
      <div className="flex border-b gap-6">
        {TABS.map((tab) => (
          <button
            key={tab.key}
            onClick={() => setActiveTab(tab.key)}
            className={cn(
              "pb-2 text-sm font-medium border-b-2 -mb-px transition-colors",
              activeTab === tab.key
                ? "border-primary text-primary"
                : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {t(tab.labelKey)}
          </button>
        ))}
      </div>

      {/* ------------------------------------------------------------------ */}
      {/* Tab Content                                                         */}
      {/* ------------------------------------------------------------------ */}
      <div>{renderTabContent()}</div>
    </div>
  );
}
