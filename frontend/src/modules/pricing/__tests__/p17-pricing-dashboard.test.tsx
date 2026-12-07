/**
 * P-17: the pricing dashboard renders real data or honest empty states.
 *
 * Fails on main: the dashboard rendered hard-coded stats ("3" active rules,
 * "$4.27", "68%") and invented books ("The Digital Marketing Handbook",
 * "Romance in the Rockies") and recommendations ("+$145/month estimated")
 * unconditionally, whatever the API returned.
 */
import React from "react";
import { screen, within } from "@testing-library/react";
import { render } from "@/test-utils";

const mockStrategies = jest.fn();
const mockRoyalty = jest.fn();
const mockScheduled = jest.fn();
const mockHistory = jest.fn();
const mockRecommendations = jest.fn();

jest.mock("../hooks", () => ({
  usePricingStrategies: () => mockStrategies(),
  useRoyaltyAnalysis: () => mockRoyalty(),
  useScheduledChanges: () => mockScheduled(),
  usePriceHistory: () => mockHistory(),
  usePriceRecommendations: () => mockRecommendations(),
}));

// Tab panels other than the overview are covered elsewhere / hidden by default.
jest.mock("../components/StrategyCards", () => ({ StrategyCards: () => null }));
jest.mock("../components/PriceHistory", () => ({ PriceHistory: () => null }));
jest.mock("../components/RoyaltyBreakdown", () => ({ RoyaltyBreakdown: () => null }));
jest.mock("next/dynamic", () => () => () => null);

import { PricingDashboard } from "../components/PricingDashboard";

const ok = <T,>(data: T) => ({ data, isLoading: false });

function emptyApi() {
  mockStrategies.mockReturnValue(ok([]));
  mockRoyalty.mockReturnValue(
    ok({
      rows: [],
      totals: { total_units: 0, total_revenue: 0, total_royalty: 0 },
      effective_rate: 0,
      optimization_tips: [],
    })
  );
  mockScheduled.mockReturnValue(ok([]));
  mockHistory.mockReturnValue(ok([]));
  mockRecommendations.mockReturnValue(ok([]));
}

beforeEach(() => {
  jest.clearAllMocks();
  emptyApi();
});

const MOCK_STRINGS = [
  "The Digital Marketing Handbook",
  "JavaScript Patterns for Beginners",
  "Romance in the Rockies",
  "+$145/month estimated",
  "$4.27",
  "68%",
  "Market Average",
];

describe("PricingDashboard (P-17)", () => {
  it("shows explicit empty states and no invented numbers when the API has no data", () => {
    render(<PricingDashboard />);

    expect(within(screen.getByTestId("stat-strategies")).getByText("0")).toBeInTheDocument();
    expect(screen.getByText("No active strategies yet")).toBeInTheDocument();
    expect(within(screen.getByTestId("stat-avg-price")).getByText("—")).toBeInTheDocument();
    expect(within(screen.getByTestId("stat-royalty-rate")).getByText("—")).toBeInTheDocument();
    expect(screen.getAllByText("No royalty data in the last 30 days")).toHaveLength(2);
    expect(within(screen.getByTestId("stat-scheduled")).getByText("0")).toBeInTheDocument();
    expect(screen.getByText("None scheduled")).toBeInTheDocument();
    expect(screen.getByTestId("recent-changes-empty")).toBeInTheDocument();
    expect(screen.getByTestId("recommendations-empty")).toBeInTheDocument();

    for (const text of MOCK_STRINGS) {
      expect(screen.queryByText(text, { exact: false })).not.toBeInTheDocument();
    }
  });

  it("renders the API's real figures, history and recommendations", () => {
    mockStrategies.mockReturnValue(
      ok([
        { id: "s1", type: "value_based", status: "active", book_ids: ["b1", "b2"] },
        { id: "s2", type: "penetration", status: "paused", book_ids: ["b3"] },
      ])
    );
    mockRoyalty.mockReturnValue(
      ok({
        rows: [
          { book_id: "b1", book_title: "A", price: 2.99, format: "ebook", royalty_rate: 0.7, units: 100, revenue: 299, royalty: 209.3 },
          { book_id: "b2", book_title: "B", price: 4.99, format: "ebook", royalty_rate: 0.7, units: 100, revenue: 499, royalty: 349.3 },
        ],
        totals: { total_units: 200, total_revenue: 798, total_royalty: 558.6 },
        effective_rate: 0.7,
        optimization_tips: [],
      })
    );
    mockScheduled.mockReturnValue(
      ok([
        { id: "c1", book_id: "b1", new_price: 3.99, execute_at: "2027-01-15T12:00:00Z", status: "pending" },
        { id: "c2", book_id: "b1", new_price: 1.99, execute_at: "2026-12-20T12:00:00Z", status: "pending" },
        { id: "c3", book_id: "b2", new_price: 1.99, execute_at: "2026-11-01T12:00:00Z", status: "executed" },
      ])
    );
    mockHistory.mockReturnValue(
      ok([
        {
          id: "h1",
          book_id: "bbbbbbbb-1111",
          old_price: 2.99,
          new_price: 3.99,
          reason: "Strategy",
          source: "manual",
          revenue_impact_pct: null,
          created_at: "2026-11-20T00:00:00Z",
        },
      ])
    );
    mockRecommendations.mockReturnValue(
      ok([
        {
          book_id: "aaaaaaaa-0000",
          strategy_type: "value_based",
          strategy_id: "s1",
          strategy_name: "Maximise royalty",
          current_price: 2.99,
          recommended_price: 3.99,
          data_state: "ok",
          method: "Price point with the highest royalty per day in the book's own royalty history.",
          reason: "Best observed: $23.27 royalty/day at $3.99, across 3 price points.",
          evidence: [],
        },
        {
          book_id: "cccccccc-0000",
          strategy_type: "value_based",
          strategy_id: "s1",
          strategy_name: "Maximise royalty",
          current_price: null,
          recommended_price: null,
          data_state: "insufficient_data",
          method: "Price point with the highest royalty per day in the book's own royalty history.",
          reason: "No royalty records with a list price for this book in the last 180 days.",
          evidence: [],
        },
      ])
    );

    render(<PricingDashboard />);

    expect(within(screen.getByTestId("stat-strategies")).getByText("1")).toBeInTheDocument();
    expect(screen.getByText("Across 2 books")).toBeInTheDocument();
    // Unit-weighted: (2.99*100 + 4.99*100) / 200 = 3.99
    expect(within(screen.getByTestId("stat-avg-price")).getByText("$3.99")).toBeInTheDocument();
    expect(within(screen.getByTestId("stat-royalty-rate")).getByText("70%")).toBeInTheDocument();
    expect(within(screen.getByTestId("stat-scheduled")).getByText("2")).toBeInTheDocument();
    expect(screen.getByText("Next on Dec 20")).toBeInTheDocument();

    const recent = screen.getByTestId("recent-changes-list");
    expect(within(recent).getByText("Book bbbbbbbb")).toBeInTheDocument();
    expect(within(recent).getByText("$2.99 → $3.99")).toBeInTheDocument();
    expect(within(recent).queryByText(/revenue/)).not.toBeInTheDocument(); // impact unknown: not shown

    const recs = screen.getByTestId("recommendations-list");
    expect(within(recs).getByText("$3.99")).toBeInTheDocument();
    expect(within(recs).getByText(/\$23\.27 royalty\/day/)).toBeInTheDocument();
    expect(within(recs).getByText("Not enough data")).toBeInTheDocument();
    expect(within(recs).getAllByText(/Method:/)).toHaveLength(2);

    for (const text of MOCK_STRINGS.slice(0, 4)) {
      expect(screen.queryByText(text, { exact: false })).not.toBeInTheDocument();
    }
  });
});
