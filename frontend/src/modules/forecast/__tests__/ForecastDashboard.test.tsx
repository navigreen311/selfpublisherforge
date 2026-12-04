import { render, screen } from "@/test-utils";

const mockGet = jest.fn();

jest.mock("@/lib/api", () => ({
  api: { get: (...args: unknown[]) => mockGet(...args) },
}));

jest.mock("@/hooks/use-translations", () => {
  const messages = jest.requireActual("@/messages/en/forecast.json");
  return {
    useTranslations: () => (key: string, values?: Record<string, unknown>) => {
      const found = key.split(".").reduce<unknown>((node, part) => (node as Record<string, unknown>)?.[part], messages);
      const text = typeof found === "string" ? found : key;
      return text.replace(/\{(\w+)\}/g, (_m, name: string) => String(values?.[name] ?? `{${name}}`));
    },
  };
});

import { ForecastDashboard } from "../components/ForecastDashboard";

const BASE = {
  currency: "USD",
  method: "linear_trend_ols",
  method_description: "Linear trend (ordinary least squares) fitted to monthly net royalties over the trailing 12 months",
  window_months_requested: 12,
  min_history_months: 6,
};

function respond(portfolio: unknown, books: unknown) {
  mockGet.mockImplementation((url: string) => {
    if (url.endsWith("/portfolio")) return Promise.resolve({ data: portfolio });
    if (url.endsWith("/books")) return Promise.resolve({ data: books });
    return Promise.reject(new Error(url));
  });
}

beforeEach(() => mockGet.mockReset());

test("states the method and window and shows the projection", async () => {
  respond(
    {
      ...BASE,
      scope: "portfolio",
      status: "ok",
      input_window: { start: "2025-01", end: "2025-08", months: 8 },
      months_of_history: 8,
      history: [{ month: "2025-08", net_revenue: "170.00" }],
      projections: [
        { month: "2025-09", net_revenue: "180.00" },
        { month: "2025-10", net_revenue: "190.00" },
        { month: "2025-11", net_revenue: "200.00" },
      ],
      projected_total: "570.00",
      trend_per_month: "10.00",
      message: null,
      available_currencies: ["USD", "GBP"],
    },
    {
      ...BASE,
      horizon_months: 3,
      portfolio_window_end: "2025-08",
      books: [
        {
          ...BASE,
          book_ref: "asin:B0NEW",
          book_id: null,
          title: "New Book",
          status: "insufficient_data",
          input_window: { start: "2025-07", end: "2025-08", months: 2 },
          months_of_history: 2,
          history: [],
          projections: null,
          projected_total: null,
          trend_per_month: null,
          message: "Not enough data",
        },
      ],
      available_currencies: ["USD"],
    },
  );
  render(<ForecastDashboard />);

  const basis = await screen.findByTestId("forecast-basis");
  expect(basis).toHaveTextContent("Method: linear_trend_ols");
  expect(basis).toHaveTextContent("Input window: 2025-01 to 2025-08 (8 months)");
  expect(basis).toHaveTextContent("ordinary least squares");
  expect(basis).toHaveTextContent("Fitted trend: $10.00 per month");
  expect(screen.getByTestId("forecast-total")).toHaveTextContent("$570.00");
  expect(screen.getByText("$200.00")).toBeInTheDocument();
  expect(screen.getByText("You also have royalties in: GBP.")).toBeInTheDocument();
  expect(await screen.findByText("Not enough data (2 of 6 months)")).toBeInTheDocument();
});

test("not enough data shows the reason and no number", async () => {
  respond(
    {
      ...BASE,
      scope: "portfolio",
      status: "insufficient_data",
      input_window: { start: "2026-01", end: "2026-03", months: 3 },
      months_of_history: 3,
      history: [],
      projections: null,
      projected_total: null,
      trend_per_month: null,
      message: "Not enough data: 3 month(s) of royalty history in the window, at least 6 needed for a forecast.",
      available_currencies: ["USD"],
    },
    { ...BASE, horizon_months: 3, portfolio_window_end: null, books: [], available_currencies: [] },
  );
  render(<ForecastDashboard />);

  const box = await screen.findByTestId("forecast-not-enough");
  expect(box).toHaveTextContent("Not enough data");
  expect(box).toHaveTextContent("at least 6 needed");
  expect(screen.queryByTestId("forecast-total")).not.toBeInTheDocument();
  expect(screen.getByTestId("forecast-basis")).toHaveTextContent("Input window: 2026-01 to 2026-03 (3 months)");
  expect(screen.queryByText(/\$\d/)).not.toBeInTheDocument();
});
