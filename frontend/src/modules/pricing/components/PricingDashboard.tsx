"use client";

import { useMemo } from "react";
import Link from "next/link";
import dynamic from "next/dynamic";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useTranslations } from "@/hooks/use-translations";
import { StrategyCards } from "./StrategyCards";
import { PriceHistory } from "./PriceHistory";
import { RoyaltyBreakdown } from "./RoyaltyBreakdown";
import {
  usePriceHistory,
  usePriceRecommendations,
  usePricingStrategies,
  useRoyaltyAnalysis,
  useScheduledChanges,
} from "../hooks";
import type { PriceRecommendation } from "../types";

const ScheduledPriceChanges = dynamic(
  () =>
    import("@/modules/pricing/components/ScheduledPriceChanges").then(
      (mod) => mod.ScheduledPriceChanges
    ),
  { ssr: false }
);

const EMPTY = "—";

function money(value: number | null | undefined): string {
  return value == null ? EMPTY : `$${value.toFixed(2)}`;
}

function shortDate(value: string): string {
  return new Date(value).toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

function StatCard({
  label,
  value,
  note,
  testId,
}: {
  label: string;
  value: string;
  note: string;
  testId: string;
}) {
  return (
    <Card className="p-4" data-testid={testId}>
      <div className="text-sm text-muted-foreground">{label}</div>
      <div className="text-2xl font-bold mt-1">{value}</div>
      <div className="text-xs text-muted-foreground mt-1">{note}</div>
    </Card>
  );
}

function RecommendationList({
  items,
  isLoading,
}: {
  items: PriceRecommendation[] | undefined;
  isLoading: boolean;
}) {
  const t = useTranslations("pricing");
  if (isLoading) {
    return <p className="text-sm text-muted-foreground">{t("loading")}</p>;
  }
  if (!items || items.length === 0) {
    return (
      <p className="text-sm text-muted-foreground" data-testid="recommendations-empty">
        {t("recommendations.empty")}
      </p>
    );
  }
  return (
    <div className="space-y-4" data-testid="recommendations-list">
      {items.map((rec) => (
        <div key={`${rec.strategy_id ?? ""}-${rec.book_id}`} className="p-4 border rounded-lg">
          <div className="flex items-start justify-between gap-4">
            <div className="flex-1 min-w-0">
              <div className="font-medium">
                {rec.strategy_name || rec.strategy_type}
                <span className="ml-2 text-xs text-muted-foreground">
                  {t("recommendations.book", { id: rec.book_id.slice(0, 8) })}
                </span>
              </div>
              <div className="text-sm text-muted-foreground mt-1">{rec.reason}</div>
              <div className="text-xs text-muted-foreground mt-2">
                {t("recommendations.method")} {rec.method}
              </div>
            </div>
            {rec.data_state === "ok" ? (
              <div className="text-right whitespace-nowrap">
                <div className="text-sm text-muted-foreground">
                  {money(rec.current_price)} →
                </div>
                <div className="text-lg font-semibold">{money(rec.recommended_price)}</div>
              </div>
            ) : (
              <Badge variant="outline">{t(`recommendations.state.${rec.data_state}`)}</Badge>
            )}
          </div>
        </div>
      ))}
    </div>
  );
}

export function PricingDashboard() {
  const t = useTranslations("pricing");
  const strategies = usePricingStrategies();
  const royalty = useRoyaltyAnalysis("30d");
  const scheduled = useScheduledChanges();
  const history = usePriceHistory(undefined, "90d");
  const recommendations = usePriceRecommendations();

  const strategyStats = useMemo(() => {
    const active = (strategies.data ?? []).filter((s) => s.status === "active");
    const books = new Set(active.flatMap((s) => s.book_ids ?? []));
    return { active: active.length, books: books.size };
  }, [strategies.data]);

  const priceStats = useMemo(() => {
    const priced = (royalty.data?.rows ?? []).filter((r) => r.price > 0 && r.units > 0);
    const units = priced.reduce((sum, r) => sum + r.units, 0);
    const avgPrice = units > 0 ? priced.reduce((sum, r) => sum + r.price * r.units, 0) / units : null;
    const revenue = royalty.data?.totals?.total_revenue ?? 0;
    const rate = revenue > 0 ? Math.round((royalty.data?.effective_rate ?? 0) * 1000) / 10 : null;
    return { avgPrice, rate };
  }, [royalty.data]);

  const scheduledStats = useMemo(() => {
    const pending = (scheduled.data ?? [])
      .filter((c) => c.status === "pending")
      .sort((a, b) => new Date(a.execute_at).getTime() - new Date(b.execute_at).getTime());
    return { count: pending.length, next: pending[0]?.execute_at };
  }, [scheduled.data]);

  const recentChanges = useMemo(
    () =>
      [...(history.data ?? [])]
        .sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime())
        .slice(0, 5),
    [history.data]
  );

  const loading = t("loading");

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold">{t("title")}</h1>
          <p className="text-muted-foreground mt-1">{t("subtitle")}</p>
        </div>
        <Link href="/pricing/simulator">
          <Button>{t("simulator.button")}</Button>
        </Link>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
        <StatCard
          testId="stat-strategies"
          label={t("stats.activeStrategies")}
          value={strategies.isLoading ? loading : String(strategyStats.active)}
          note={
            strategyStats.active > 0
              ? t("stats.activeRulesCount", { count: strategyStats.books })
              : t("stats.noStrategies")
          }
        />
        <StatCard
          testId="stat-avg-price"
          label={t("stats.avgPrice")}
          value={royalty.isLoading ? loading : money(priceStats.avgPrice)}
          note={priceStats.avgPrice == null ? t("stats.noRoyaltyData") : t("stats.avgPriceNote")}
        />
        <StatCard
          testId="stat-royalty-rate"
          label={t("stats.avgRoyaltyRate")}
          value={royalty.isLoading ? loading : priceStats.rate == null ? EMPTY : `${priceStats.rate}%`}
          note={priceStats.rate == null ? t("stats.noRoyaltyData") : t("stats.avgRoyaltyRateNote")}
        />
        <StatCard
          testId="stat-scheduled"
          label={t("stats.scheduledChanges")}
          value={scheduled.isLoading ? loading : String(scheduledStats.count)}
          note={
            scheduledStats.next
              ? t("stats.nextChangeOn", { date: shortDate(scheduledStats.next) })
              : t("stats.noneScheduled")
          }
        />
      </div>

      <Tabs defaultValue="overview" className="space-y-6">
        <TabsList>
          <TabsTrigger value="overview">{t("tabs.overview")}</TabsTrigger>
          <TabsTrigger value="strategies">{t("tabs.strategies")}</TabsTrigger>
          <TabsTrigger value="history">{t("tabs.history")}</TabsTrigger>
          <TabsTrigger value="analysis">{t("tabs.analysis")}</TabsTrigger>
        </TabsList>

        <TabsContent value="overview" className="space-y-6">
          <Card className="p-6">
            <h3 className="text-lg font-semibold mb-4">{t("recentChanges.title")}</h3>
            {history.isLoading ? (
              <p className="text-sm text-muted-foreground">{loading}</p>
            ) : recentChanges.length === 0 ? (
              <p className="text-sm text-muted-foreground" data-testid="recent-changes-empty">
                {t("recentChanges.empty")}
              </p>
            ) : (
              <div className="space-y-3" data-testid="recent-changes-list">
                {recentChanges.map((change) => (
                  <div key={change.id} className="flex items-center justify-between p-3 bg-muted rounded-lg">
                    <div>
                      <div className="font-medium">
                        {t("recommendations.book", { id: change.book_id.slice(0, 8) })}
                      </div>
                      <div className="text-sm text-muted-foreground">
                        {shortDate(change.created_at)}
                        {change.reason ? ` · ${change.reason}` : ""}
                      </div>
                    </div>
                    <div className="text-right">
                      <div className="font-medium">
                        {money(change.old_price ?? null)} → {money(change.new_price)}
                      </div>
                      {change.revenue_impact_pct != null && (
                        <div
                          className={`text-sm ${change.revenue_impact_pct >= 0 ? "text-green-600" : "text-red-600"}`}
                        >
                          {change.revenue_impact_pct >= 0 ? "+" : ""}
                          {change.revenue_impact_pct.toFixed(1)}% {t("recentChanges.revenue")}
                        </div>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </Card>

          <ScheduledPriceChanges />

          <Card className="p-6">
            <h3 className="text-lg font-semibold mb-1">{t("recommendations.title")}</h3>
            <p className="text-sm text-muted-foreground mb-4">{t("recommendations.subtitle")}</p>
            <RecommendationList items={recommendations.data} isLoading={recommendations.isLoading} />
          </Card>
        </TabsContent>

        <TabsContent value="strategies" className="space-y-6">
          <StrategyCards />
          <Card className="p-6">
            <h3 className="text-lg font-semibold mb-1">{t("recommendations.title")}</h3>
            <p className="text-sm text-muted-foreground mb-4">{t("recommendations.subtitle")}</p>
            <RecommendationList items={recommendations.data} isLoading={recommendations.isLoading} />
          </Card>
        </TabsContent>

        <TabsContent value="history" className="space-y-6">
          <PriceHistory />
        </TabsContent>

        <TabsContent value="analysis" className="space-y-6">
          <RoyaltyBreakdown />
        </TabsContent>
      </Tabs>
    </div>
  );
}
