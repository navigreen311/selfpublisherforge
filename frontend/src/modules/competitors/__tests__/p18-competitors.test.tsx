/**
 * P-18: competitor finder frontend talks to real routes and shows no fake data.
 *
 * On main: the alerts panel offered "Create Alert" (the backend only echoed
 * the body), alert toggles sent `active` (no such field), the compare table
 * showed a hard-coded "Meal Plans / Shopping Lists" checklist with every cell
 * ticked, and the strategy button sent the same request as "Compare".
 */
import React from "react";
import { render, screen, fireEvent, waitFor, renderHook } from "@testing-library/react";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPatch = jest.fn();
const mockDelete = jest.fn();

jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    patch: (...args: unknown[]) => mockPatch(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
  },
}));

// Radix Select does not open in jsdom; a native <select> keeps the same contract.
jest.mock("@/components/ui/select", () => {
  const ReactLib = jest.requireActual("react");
  return {
    Select: ({ value, onValueChange, children }: { value: string; onValueChange: (v: string) => void; children: React.ReactNode }) =>
      ReactLib.createElement(
        "select",
        { "data-testid": "book-select", value, onChange: (e: { target: { value: string } }) => onValueChange(e.target.value) },
        ReactLib.createElement("option", { value: "" }, "-"),
        children,
      ),
    SelectTrigger: () => null,
    SelectValue: () => null,
    SelectContent: ({ children }: { children: React.ReactNode }) => ReactLib.createElement(ReactLib.Fragment, null, children),
    SelectItem: ({ value, children }: { value: string; children: React.ReactNode }) =>
      ReactLib.createElement("option", { value }, children),
  };
});

import * as hooks from "../hooks";
import {
  useCompetitorAnalyses,
  useCompetitorAnalysis,
  useGapAnalysisStatus,
  useCompareBooks,
} from "../hooks";
import { AlertsPanel } from "@/components/competitor-finder/AlertsPanel";
import { CompareBooks } from "@/components/competitor-finder/CompareBooks";
import { CompetitorCard } from "@/components/competitor-finder/CompetitorCard";

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const Wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return Wrapper;
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe("formerly dead calls now hit mounted backend routes", () => {
  it("lists analyses from GET /competitors/analyses", async () => {
    mockGet.mockResolvedValueOnce({ data: [] });
    const { result } = renderHook(() => useCompetitorAnalyses(), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith("/api/v1/competitors/analyses");
  });

  it("reads one analysis from GET /competitors/analyses/{id}", async () => {
    mockGet.mockResolvedValueOnce({ data: { id: "a1", weaknesses: [] } });
    const { result } = renderHook(() => useCompetitorAnalysis("a1"), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith("/api/v1/competitors/analyses/a1");
  });

  it("reads a gap analysis from GET /competitors/gap-analysis/{id}", async () => {
    mockGet.mockResolvedValueOnce({ data: { id: "g1", status: "completed" } });
    const { result } = renderHook(() => useGapAnalysisStatus("g1"), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith("/api/v1/competitors/gap-analysis/g1");
  });

  it("has no hook for creating alert rules (the endpoint was removed)", () => {
    expect((hooks as Record<string, unknown>).useCreateAlert).toBeUndefined();
  });

  it("sends generate_strategy only when asked", async () => {
    mockPost.mockResolvedValue({ data: { books: [], feature_list: [], strategy: null } });
    const { result } = renderHook(() => useCompareBooks(), { wrapper: wrapper() });
    await result.current.mutateAsync({ book_ids: ["a", "b"], generate_strategy: true });
    expect(mockPost).toHaveBeenCalledWith("/api/v1/competitors/compare", {
      book_ids: ["a", "b"],
      generate_strategy: true,
    });
  });
});

describe("AlertsPanel shows stored alerts only", () => {
  const alert = {
    id: "al-1",
    org_id: "o",
    alert_type: "price_change",
    severity: "warning",
    title: "Price changed",
    description: "From $9.99 to $4.99",
    read: false,
    dismissed: false,
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
  };

  beforeEach(() => {
    mockGet.mockImplementation((url: string) => {
      if (url === "/api/v1/competitors/alerts") return Promise.resolve({ data: [alert] });
      if (url === "/api/v1/competitors/alerts/history")
        return Promise.resolve({ data: { events: [], total: 0, page: 1, limit: 20 } });
      return Promise.reject(new Error(`unexpected GET ${url}`));
    });
    mockPatch.mockResolvedValue({ data: { ...alert, read: true } });
  });

  it("renders the alert and offers no rule creation", async () => {
    const W = wrapper();
    render(<W><AlertsPanel /></W>);
    expect(await screen.findByText("Price changed")).toBeInTheDocument();
    expect(screen.getByText("From $9.99 to $4.99")).toBeInTheDocument();
    expect(screen.queryByText(/Create Alert/i)).not.toBeInTheDocument();
  });

  it("marks an alert read with PATCH {read: true}", async () => {
    const W = wrapper();
    render(<W><AlertsPanel /></W>);
    await screen.findByText("Price changed");
    fireEvent.click(screen.getByText("Mark as read").closest("button")!);
    await waitFor(() =>
      expect(mockPatch).toHaveBeenCalledWith("/api/v1/competitors/alerts/al-1", { read: true }),
    );
  });

  it("dismisses an alert with PATCH {dismissed: true}", async () => {
    const W = wrapper();
    render(<W><AlertsPanel /></W>);
    await screen.findByText("Price changed");
    fireEvent.click(screen.getByText("Dismiss").closest("button")!);
    await waitFor(() =>
      expect(mockPatch).toHaveBeenCalledWith("/api/v1/competitors/alerts/al-1", { dismissed: true }),
    );
  });
});

describe("CompareBooks has no invented content", () => {
  const books = [
    { id: "b1", asin: "B000000001", title: "First Book", bsr: 100 },
    { id: "b2", asin: "B000000002", title: "Second Book", bsr: 200 },
  ];

  function selectTwo() {
    const W = wrapper();
    render(<W><CompareBooks trackedCompetitors={books} /></W>);
    const selects = screen.getAllByTestId("book-select");
    fireEvent.change(selects[0], { target: { value: "b1" } });
    fireEvent.change(selects[1], { target: { value: "b2" } });
  }

  it("does not render the hard-coded feature checklist", () => {
    selectTwo();
    expect(screen.getAllByText("Weaknesses", { selector: "td" }).length).toBeGreaterThan(0);
    expect(screen.queryByText("Meal Plans")).not.toBeInTheDocument();
    expect(screen.queryByText("Shopping Lists")).not.toBeInTheDocument();
  });

  it("asks for a strategy with generate_strategy and shows stored weaknesses", async () => {
    mockPost.mockResolvedValueOnce({
      data: {
        books: [
          { id: "b1", title: "First Book", weaknesses: [], is_user_book: true },
          { id: "b2", title: "Second Book", weaknesses: ["Recipes are hard to follow"] },
        ],
        feature_list: [],
        strategy: "Lead with clear, tested recipes.",
      },
    });
    selectTwo();
    fireEvent.click(screen.getByText("Generate Differentiation Strategy").closest("button")!);
    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith("/api/v1/competitors/compare", {
        book_ids: ["b1", "b2"],
        my_project_id: "b1",
        generate_strategy: true,
      }),
    );
    expect(await screen.findByText("Recipes are hard to follow")).toBeInTheDocument();
    expect(screen.getByText("Lead with clear, tested recipes.")).toBeInTheDocument();
  });
});

describe("CompetitorCard says when there is no market data", () => {
  it("labels a row tracked without live data", () => {
    render(
      <CompetitorCard
        competitor={{ id: "c1", asin: "B0ABC12345", title: "B0ABC12345", data_source: "unavailable" }}
        onViewDetails={() => undefined}
        onRemove={() => undefined}
      />,
    );
    expect(screen.getByTestId("no-market-data")).toHaveTextContent("No live market data yet");
  });
});
