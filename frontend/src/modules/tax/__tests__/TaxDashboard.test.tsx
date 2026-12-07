import { act, fireEvent, render, screen, waitFor } from "@/test-utils";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockDelete = jest.fn();

jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
  },
}));

jest.mock("@/hooks/use-translations", () => {
  const messages = jest.requireActual("@/messages/en/tax.json");
  return {
    useTranslations: () => (key: string, values?: Record<string, unknown>) => {
      const found = key.split(".").reduce<unknown>((node, part) => (node as Record<string, unknown>)?.[part], messages);
      const text = typeof found === "string" ? found : key;
      return text.replace(/\{(\w+)\}/g, (_m, name: string) => String(values?.[name] ?? `{${name}}`));
    },
  };
});

import { TaxDashboard } from "../components/TaxDashboard";
import { TAX_DISCLAIMER_FALLBACK, TaxDisclaimer } from "../components/TaxDisclaimer";

const DISCLAIMER =
  "Estimates only, not tax advice. These figures are computed from the royalty reports and expenses " +
  "you entered, using the assumptions stated with them. SelfPublisherForge is not a tax advisor; " +
  "confirm amounts and deadlines with a qualified tax professional.";

const quarter = (n: number, payment: string) => ({
  quarter: n,
  period_start: "2026-01-01",
  period_end: "2026-03-31",
  due_date: "2026-04-15",
  income: n === 1 ? "7778.42" : "0.00",
  expenses: n === 1 ? "500.00" : "0.00",
  net_profit: n === 1 ? "7278.42" : "0.00",
  estimated_payment: payment,
});

const ESTIMATES = {
  tax_year: 2026,
  currency: "USD",
  assumed_rate: "0.25",
  rate_source: "default",
  method: "Per IRS estimated-tax period: ... max(income - expenses, 0) x 25.00% (a placeholder default -- set your own).",
  quarters: [quarter(1, "1819.61"), quarter(2, "0.00"), quarter(3, "0.00"), quarter(4, "0.00")],
  annual_income: "7778.42",
  annual_expenses: "500.00",
  annual_net_profit: "7278.42",
  annual_estimated_payment: "1819.61",
  excluded_currencies: [{ currency: "GBP", royalty_records: 0, expenses: 1 }],
  has_data: true,
  disclaimer: DISCLAIMER,
};

const EXPENSES = {
  tax_year: 2026,
  items: [
    {
      id: "e1",
      category: "editing",
      description: "Line edit",
      vendor: null,
      amount: "500.00",
      currency: "USD",
      expense_date: "2026-02-10",
      tax_year: 2026,
      book_id: null,
      notes: null,
      created_at: "",
      updated_at: "",
    },
  ],
  totals_by_category: [],
  disclaimer: DISCLAIMER,
};

beforeEach(() => {
  mockGet.mockReset();
  mockPost.mockReset();
  mockDelete.mockReset();
  mockGet.mockImplementation((url: string) => {
    if (url.endsWith("/estimates")) return Promise.resolve({ data: ESTIMATES });
    if (url.endsWith("/expenses")) return Promise.resolve({ data: EXPENSES });
    if (url.endsWith("/expense-categories")) return Promise.resolve({ data: { categories: ["editing", "advertising"] } });
    return Promise.reject(new Error(url));
  });
});

test("the disclaimer is shown even before any figure loads", () => {
  render(<TaxDisclaimer />);
  expect(screen.getByTestId("tax-disclaimer")).toHaveTextContent(TAX_DISCLAIMER_FALLBACK);
  expect(TAX_DISCLAIMER_FALLBACK).toBe(DISCLAIMER); // same text as the backend constant
});

test("renders the quarterly figures with the disclaimer, rate basis and method", async () => {
  render(<TaxDashboard />);

  expect(await screen.findByTestId("tax-annual-estimate")).toHaveTextContent("$1,819.61");
  expect(screen.getByTestId("tax-disclaimer")).toHaveTextContent(DISCLAIMER);
  expect(screen.getByTestId("tax-rate-note")).toHaveTextContent("Using the placeholder rate of 25%. Enter your own rate.");
  expect(screen.getByTestId("tax-method")).toHaveTextContent("max(income - expenses, 0)");
  expect(screen.getByText(/Not included \(other currency\): GBP/)).toBeInTheDocument();
  expect(screen.getByText("Line edit")).toBeInTheDocument();
});

test("a user rate is sent as a fraction", async () => {
  render(<TaxDashboard />);
  await screen.findByTestId("tax-annual-estimate");

  fireEvent.change(screen.getByLabelText("Assumed combined rate (%)"), { target: { value: "30" } });

  await waitFor(() =>
    expect(mockGet).toHaveBeenCalledWith("/api/v1/tax/estimates", {
      params: expect.objectContaining({ assumed_rate: "0.3", currency: "USD" }),
    }),
  );
});

test("adds and deletes expenses", async () => {
  mockPost.mockResolvedValue({ data: { ...EXPENSES.items[0], id: "e2" } });
  mockDelete.mockResolvedValue({ data: null });
  render(<TaxDashboard />);
  await screen.findByText("Line edit");

  fireEvent.change(screen.getByLabelText("Description"), { target: { value: "Cover art" } });
  fireEvent.change(screen.getByLabelText("Amount"), { target: { value: "250.00" } });
  fireEvent.change(screen.getByLabelText("Category"), { target: { value: "advertising" } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Add expense" }));
  });
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  expect(mockPost.mock.calls[0][0]).toBe("/api/v1/tax/expenses");
  expect(mockPost.mock.calls[0][1]).toMatchObject({
    category: "advertising",
    description: "Cover art",
    amount: "250.00",
    currency: "USD",
    vendor: null,
  });

  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Delete expense Line edit" }));
  });
  await waitFor(() => expect(mockDelete).toHaveBeenCalledWith("/api/v1/tax/expenses/e1"));
});
