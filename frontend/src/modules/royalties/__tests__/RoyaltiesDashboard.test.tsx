import { act, fireEvent, render, screen, waitFor } from "@/test-utils";

const mockGet = jest.fn();
const mockPost = jest.fn();

jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
  },
}));

// Real English strings from this module's namespace file, with {placeholders}.
jest.mock("@/hooks/use-translations", () => {
  const messages = jest.requireActual("@/messages/en/royalties.json");
  return {
    useTranslations: () => (key: string, values?: Record<string, unknown>) => {
      const found = key.split(".").reduce<unknown>((node, part) => (node as Record<string, unknown>)?.[part], messages);
      const text = typeof found === "string" ? found : key;
      return text.replace(/\{(\w+)\}/g, (_m, name: string) => String(values?.[name] ?? `{${name}}`));
    },
  };
});

import { RoyaltiesDashboard } from "../components/RoyaltiesDashboard";
import { formatMoney } from "../hooks";

const WINDOW = { start: null, end: null, basis: "period_start" };

function respond(summary: unknown, platforms: unknown, books: unknown) {
  mockGet.mockImplementation((url: string) => {
    if (url.endsWith("/summary")) return Promise.resolve({ data: summary });
    if (url.endsWith("/breakdown/platforms")) return Promise.resolve({ data: platforms });
    if (url.endsWith("/breakdown/books")) return Promise.resolve({ data: books });
    return Promise.reject(new Error(`unexpected ${url}`));
  });
}

beforeEach(() => {
  mockGet.mockReset();
  mockPost.mockReset();
});

test("shows the empty state when there is no royalty data", async () => {
  respond(
    { window: WINDOW, totals: [], monthly: [], has_data: false },
    { window: WINDOW, rows: [], totals: [] },
    { window: WINDOW, rows: [], totals: [] },
  );
  render(<RoyaltiesDashboard />);
  expect(await screen.findByText("No royalty data yet")).toBeInTheDocument();
});

test("renders totals per currency and the per-platform and per-book breakdowns", async () => {
  respond(
    {
      window: WINDOW,
      totals: [
        { currency: "USD", net_revenue: "7778.42", gross_revenue: "9000.00", net_units: 700, records: 19 },
        { currency: "GBP", net_revenue: "8.00", gross_revenue: "8.00", net_units: 1, records: 1 },
      ],
      monthly: [{ month: "2026-01", currency: "USD", net_revenue: "2276.17", net_units: 200 }],
      has_data: true,
    },
    {
      window: WINDOW,
      rows: [
        { platform: "kdp", currency: "USD", net_revenue: "6863.20", gross_revenue: "0", net_units: 600, books: 1, records: 10 },
      ],
      totals: [],
    },
    {
      window: WINDOW,
      rows: [
        {
          book_ref: "asin:B0ABC12345",
          book_id: null,
          title: "Keto Cookbook Secrets",
          isbn: null,
          asin: "B0ABC12345",
          currency: "USD",
          net_revenue: "6863.20",
          gross_revenue: "0",
          net_units: 600,
          platforms: ["kdp"],
        },
      ],
      totals: [],
    },
  );
  render(<RoyaltiesDashboard />);

  const totals = await screen.findAllByTestId("royalty-total");
  expect(totals).toHaveLength(2);
  expect(totals[0]).toHaveTextContent("$7,778.42");
  expect(totals[1]).toHaveTextContent("£8.00");
  expect(screen.getByText("Amounts in different currencies are shown separately and never added together.")).toBeInTheDocument();
  expect(screen.getAllByText("Amazon KDP").length).toBeGreaterThan(0);
  expect(screen.getByText("Keto Cookbook Secrets")).toBeInTheDocument();
  expect(screen.getByText("Not linked to a book in your catalogue")).toBeInTheDocument();
  expect(screen.getByText("2026-01")).toBeInTheDocument();
});

test("imports a CSV and reports created / unchanged counts", async () => {
  respond(
    { window: WINDOW, totals: [], monthly: [], has_data: false },
    { window: WINDOW, rows: [], totals: [] },
    { window: WINDOW, rows: [], totals: [] },
  );
  mockPost.mockResolvedValue({
    data: {
      import_batch_id: "b",
      platform: "kdp",
      rows_read: 10,
      records_imported: 0,
      records_created: 0,
      records_updated: 0,
      records_unchanged: 10,
      records_skipped: 0,
      errors: [],
    },
  });
  render(<RoyaltiesDashboard />);

  fireEvent.change(screen.getByLabelText("Distributor"), { target: { value: "kdp" } });
  const file = new File(["Royalty Date,ASIN,Title\n2026-01,B0X,Book\n"], "kdp.csv", { type: "text/csv" });
  fireEvent.change(screen.getByLabelText("CSV file"), { target: { files: [file] } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: /Import report/ }));
  });

  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  expect(mockPost).toHaveBeenCalledWith("/api/v1/royalties/import", {
    platform: "kdp",
    csv_text: "Royalty Date,ASIN,Title\n2026-01,B0X,Book\n",
    file_name: "kdp.csv",
  });
  expect(await screen.findByTestId("royalty-import-result")).toHaveTextContent(
    "Read 10 rows: 0 new, 0 updated, 10 unchanged, 0 skipped.",
  );
});

test("formatMoney never invents a number", () => {
  expect(formatMoney(null, "USD")).toBe("\u2014");
  expect(formatMoney("1819.61", "USD")).toBe("$1,819.61");
});
