import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { SeriesDashboard, formatRate } from "../SeriesDashboard";
import * as hooks from "../../hooks";
import type { ReadThroughResponse, SeriesListResponse, SeriesMethod } from "../../types";

jest.mock("../../hooks", () => ({
  useSeriesList: jest.fn(),
  useReadThrough: jest.fn(),
  useCandidateBooks: jest.fn(),
  useSetSeriesBooks: jest.fn(),
}));

const mocked = hooks as jest.Mocked<typeof hooks>;

const method: SeriesMethod = {
  readers: "readers(N) = net units of book N + KENP pages read of book N / KENP page count of book N",
  read_through_from_book_one: "readers(N) / readers(1), both counted over the same window",
  read_through_from_previous: "readers(N) / readers(N-1), both counted over the same window",
  window: "consecutive calendar windows",
  data_source: "sales_data first, never both added together",
  minimum_book_one_readers: 10,
  notes: ["Rates above 1 are reported as they are."],
};

const list: SeriesListResponse = {
  method,
  items: [
    {
      id: "s1",
      name: "Moon Garden",
      book_type: "coloring",
      book_count: 3,
      state: "ok",
      reason: null,
      series_read_through: 0.2727,
      window_days: 90,
    },
    {
      id: "s2",
      name: "Tiny Series",
      book_type: "puzzle",
      book_count: 1,
      state: "insufficient_data",
      reason: "fewer_than_two_books",
      series_read_through: null,
      window_days: 90,
    },
  ],
};

const step = (position: number, title: string, fromOne: number | null, fromPrev: number | null) => ({
  position,
  book_id: `b${position}`,
  title,
  units: 10 * position,
  kenp_pages_read: 0,
  readers: fromOne === null ? null : 110 * fromOne,
  read_through_from_book_one: fromOne,
  read_through_from_previous: fromPrev,
  state: fromOne === null ? ("insufficient_data" as const) : ("ok" as const),
  reason: fromOne === null ? "kenp_page_count_unknown" : null,
});

const latest = {
  start: "2026-09-02",
  end: "2026-11-30",
  data_source: "sales_data" as const,
  state: "ok" as const,
  reason: null,
  book_one_readers: 110,
  series_read_through: null,
  steps: [step(1, "Zinnia", 1, null), step(2, "Aster", 0.5, 0.5), step(3, "Marigold", null, null)],
};

const detail: ReadThroughResponse = {
  series: { id: "s1", name: "Moon Garden", book_type: "coloring", book_count: 3 },
  method,
  books: [
    { position: 1, book_id: "b1", title: "Zinnia", kenp_page_count: 300 },
    { position: 2, book_id: "b2", title: "Aster", kenp_page_count: 300 },
    { position: 3, book_id: "b3", title: "Marigold", kenp_page_count: null },
  ],
  state: "ok",
  reason: null,
  latest,
  trend: [
    {
      ...latest,
      start: "2026-06-04",
      end: "2026-09-01",
      state: "insufficient_data",
      reason: "no_sales_data",
      data_source: "none",
      book_one_readers: 0,
      steps: [],
    },
    latest,
  ],
};

const mutate = jest.fn();

function setup(overrides: { list?: unknown; detail?: unknown } = {}) {
  mocked.useSeriesList.mockReturnValue({
    data: list,
    isLoading: false,
    error: null,
    refetch: jest.fn(),
    ...(overrides.list as object),
  } as never);
  mocked.useReadThrough.mockReturnValue({
    data: detail,
    isLoading: false,
    error: null,
    refetch: jest.fn(),
    ...(overrides.detail as object),
  } as never);
  mocked.useCandidateBooks.mockReturnValue({
    data: [
      { book_id: "b1", title: "Zinnia", kenp_page_count: 300 },
      { book_id: "b9", title: "Orchid", kenp_page_count: null },
    ],
  } as never);
  mocked.useSetSeriesBooks.mockReturnValue({ mutate, isPending: false } as never);
  return render(<SeriesDashboard />);
}

beforeEach(() => jest.clearAllMocks());

describe("formatRate", () => {
  it("formats a ratio as a percentage and keeps null as null", () => {
    expect(formatRate(0.2727)).toBe("27.3%");
    expect(formatRate(2)).toBe("200.0%");
    expect(formatRate(null)).toBeNull();
  });
});

describe("SeriesDashboard", () => {
  it("lists series with their headline rate or an explicit insufficient-data state", () => {
    setup();
    const listEl = screen.getByTestId("series-list");
    expect(within(listEl).getByText("Moon Garden")).toBeInTheDocument();
    expect(within(listEl).getByText(/27\.3%/)).toBeInTheDocument();
    expect(within(listEl).getByText("The series needs at least two books in reading order.")).toBeInTheDocument();
    expect(within(listEl).getAllByText("Insufficient data").length).toBe(1);
  });

  it("shows the funnel in series order with rates, and no number where data is insufficient", () => {
    setup();
    const funnel = screen.getByTestId("series-funnel");
    expect(within(funnel).getByText("Funnel, 2026-09-02 to 2026-11-30")).toBeInTheDocument();
    expect(within(funnel).getByText("Source: Daily sales (units + KENP)")).toBeInTheDocument();
    const order = ["funnel-step-1", "funnel-step-2", "funnel-step-3"].map((id) =>
      within(funnel).getByTestId(id)
    );
    expect(order[0]).toHaveTextContent("Book 1 · Zinnia");
    expect(order[1]).toHaveTextContent("From book 1: 50.0%");
    expect(order[1]).toHaveTextContent("From previous: 50.0%");
    expect(order[2]).toHaveTextContent("From book 1: —");
    expect(order[2]).toHaveTextContent("KENP pages were read but the book has no KENP page count.");
  });

  it("states the method on the page", () => {
    setup();
    const panel = screen.getByTestId("series-method");
    expect(panel).toHaveTextContent("readers(N) / readers(1), both counted over the same window");
    expect(panel).toHaveTextContent("Minimum book-1 readers: 10");
    expect(panel).toHaveTextContent("KENP page count of book N");
  });

  it("shows the trend with the reason state for empty windows", () => {
    setup();
    const trend = screen.getByTestId("series-trend");
    expect(within(trend).getByText("2026-06-04 – 2026-09-01")).toBeInTheDocument();
    expect(within(trend).getByText("Insufficient data")).toBeInTheDocument();
  });

  it("changes the window and asks for the new window", () => {
    setup();
    fireEvent.change(screen.getByLabelText("Window"), { target: { value: "30" } });
    expect(mocked.useSeriesList).toHaveBeenLastCalledWith(30);
    expect(mocked.useReadThrough).toHaveBeenLastCalledWith("s1", 30, 4);
  });

  it("selects another series", () => {
    setup();
    fireEvent.click(screen.getByText("Tiny Series"));
    expect(mocked.useReadThrough).toHaveBeenLastCalledWith("s2", 90, 4);
  });

  it("reorders, adds and saves the books in reading order", () => {
    setup();
    fireEvent.click(screen.getByLabelText("Move Marigold up"));
    fireEvent.click(screen.getByLabelText("Remove Zinnia"));
    fireEvent.change(screen.getByLabelText("Add a book"), { target: { value: "b9" } });
    const order = screen.getByTestId("series-book-order");
    expect(within(order).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "1.Marigold",
      "2.Aster",
      "3.Orchid",
    ]);
    fireEvent.click(screen.getByText("Save order"));
    expect(mutate).toHaveBeenCalledWith(["b3", "b2", "b9"], expect.any(Object));
    const { onSuccess } = mutate.mock.calls[0][1];
    act(() => onSuccess());
    expect(screen.getByText("Order saved")).toBeInTheDocument();
  });

  it("renders the empty state when there are no series", () => {
    setup({ list: { data: { items: [], method } } });
    expect(screen.getByText("No series yet")).toBeInTheDocument();
  });

  it("renders the error state when the list fails", () => {
    setup({ list: { data: undefined, error: new Error("boom") } });
    expect(screen.getByText("Could not load series analytics.")).toBeInTheDocument();
  });
});
