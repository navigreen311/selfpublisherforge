import React from "react";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { render } from "@/test-utils";

// P-07: the review components render what the real API returns -- the
// embeddable widget manager, CSV import, alert rules limited to the checks
// the backend runs, and a back-matter score that comes from the API instead
// of being invented on the client.

const mutation = (overrides: Record<string, unknown> = {}) => ({
  mutate: jest.fn(),
  isPending: false,
  isError: false,
  error: null,
  data: undefined,
  ...overrides,
});

const mockWidgets = jest.fn();
const mockCreateWidget = mutation();
const mockUpdateWidget = mutation();
const mockDeleteWidget = mutation();
const mockImport = jest.fn();
const mockOptimize = jest.fn();

jest.mock("@/modules/reviews/hooks", () => ({
  useReviewWidgets: () => mockWidgets(),
  useCreateReviewWidget: () => mockCreateWidget,
  useUpdateReviewWidget: () => mockUpdateWidget,
  useDeleteReviewWidget: () => mockDeleteWidget,
  useImportReviews: () => mockImport(),
  useOptimizeBackMatter: () => mockOptimize(),
}));

import { ReviewWidgetManager } from "../ReviewWidgetManager";
import { ImportReviews } from "../ImportReviews";
import { ReviewAlertsTab } from "../ReviewAlertsTab";
import { BackOfBookOptimizer } from "../BackOfBookOptimizer";

const widget = {
  id: "w1",
  book_id: "b1",
  book_title: "My Novel",
  public_token: "tok_abcdefghijklmnopqrstuvwxyz0123456789",
  enabled: true,
  title: null,
  max_reviews: 10,
  show_reviewer_name: true,
  published_review_count: 3,
  script_path: "/api/v1/public/reviews/widgets/tok_abcdefghijklmnopqrstuvwxyz0123456789.js",
  data_path: "/api/v1/public/reviews/widgets/tok_abcdefghijklmnopqrstuvwxyz0123456789",
  created_at: "2026-12-03T00:00:00Z",
};

beforeEach(() => {
  jest.clearAllMocks();
  mockWidgets.mockReturnValue({ data: [widget], isLoading: false });
  mockImport.mockReturnValue(mutation());
  mockOptimize.mockReturnValue(mutation());
});

describe("ReviewWidgetManager", () => {
  it("shows the embed script for each widget and only offers books not yet opted in", () => {
    render(
      <ReviewWidgetManager
        books={[
          { book_id: "b1", title: "My Novel" },
          { book_id: "b2", title: "Second Book" },
        ]}
      />,
    );
    expect(screen.getByText(/<script src=".*\/api\/v1\/public\/reviews\/widgets\/tok_.*\.js" async><\/script>/)).toBeInTheDocument();
    expect(screen.getByText("3 reviews shown")).toBeInTheDocument();
    const options = screen.getAllByRole("option").map((o) => o.textContent);
    expect(options).toContain("Second Book");
    expect(options).not.toContain("My Novel");
  });

  it("creates, pauses and rotates through the API", async () => {
    const user = userEvent.setup();
    render(<ReviewWidgetManager books={[{ book_id: "b2", title: "Second Book" }]} />);

    await user.selectOptions(screen.getByLabelText("Book"), "b2");
    await user.click(screen.getByRole("button", { name: "Create widget" }));
    expect(mockCreateWidget.mutate).toHaveBeenCalledWith({ book_id: "b2" }, expect.anything());

    await user.click(screen.getByRole("button", { name: "Pause" }));
    expect(mockUpdateWidget.mutate).toHaveBeenCalledWith({ id: "w1", updates: { enabled: false } });

    await user.click(screen.getByRole("button", { name: /New link/ }));
    expect(mockUpdateWidget.mutate).toHaveBeenCalledWith({ id: "w1", updates: { rotate_token: true } });
  });
});

describe("ImportReviews", () => {
  it("posts the pasted CSV for the chosen book and reports the result", async () => {
    const m = mutation();
    mockImport.mockReturnValue(m);
    const user = userEvent.setup();
    const { rerender } = render(<ImportReviews books={[{ id: "b1", title: "My Novel" }]} />);

    await user.selectOptions(screen.getByLabelText("Book"), "b1");
    await user.type(screen.getByLabelText("CSV"), "rating{enter}5");
    await user.click(screen.getByRole("button", { name: "Import" }));
    expect(m.mutate).toHaveBeenCalledWith(
      { book_id: "b1", source: "amazon", csv_text: "rating\n5" },
      expect.anything(),
    );

    mockImport.mockReturnValue(
      mutation({ data: { imported: 4, skipped_duplicates: 1, errors: [{ row: 3, error: "rating is required" }] } }),
    );
    rerender(<ImportReviews books={[{ id: "b1", title: "My Novel" }]} />);
    expect(screen.getByTestId("import-result")).toHaveTextContent(
      "Imported 4, skipped 1 duplicates, 1 rows with errors.",
    );
    expect(screen.getByText("Row 3: rating is required")).toBeInTheDocument();
  });
});

describe("ReviewAlertsTab", () => {
  it("offers only the alert types the backend checker runs and creates a rule", async () => {
    const onCreateRule = jest.fn();
    const user = userEvent.setup();
    render(
      <ReviewAlertsTab
        rules={[]}
        notifications={[]}
        books={[{ book_id: "b1", title: "My Novel" }]}
        onCreateRule={onCreateRule}
        onToggleRule={jest.fn()}
        onDeleteRule={jest.fn()}
        onAcknowledge={jest.fn()}
      />,
    );
    const typeOptions = Array.from(
      (screen.getByLabelText("Alert type") as HTMLSelectElement).options,
    ).map((o) => o.value);
    expect(typeOptions).toEqual(["negative_spike", "velocity_drop", "rating_decline", "competitor_surge"]);

    await user.selectOptions(screen.getByLabelText("Alert type"), "rating_decline");
    await user.selectOptions(screen.getByLabelText("Books"), "b1");
    await user.click(screen.getByRole("button", { name: /Create Alert|createAlert/i }));
    expect(onCreateRule).toHaveBeenCalledWith("rating_decline", "b1");
  });

  it("pauses a rule and acknowledges a fired alert", async () => {
    const onToggleRule = jest.fn();
    const onAcknowledge = jest.fn();
    const user = userEvent.setup();
    render(
      <ReviewAlertsTab
        rules={[
          {
            id: "r1",
            alert_type: "velocity_drop" as never,
            book_id: null,
            book_title: null,
            config: {},
            delivery_channels: ["in_app"],
            active: true,
            created_at: "2026-12-01T00:00:00Z",
          },
        ]}
        notifications={[
          {
            id: "n1",
            alert_type: "negative_spike",
            title: "Negative spike",
            message: "3 negative reviews this week",
            book_id: "b1",
            book_title: "My Novel",
            severity: "high",
            read: false,
            created_at: new Date().toISOString(),
          },
        ]}
        onCreateRule={jest.fn()}
        onToggleRule={onToggleRule}
        onDeleteRule={jest.fn()}
        onAcknowledge={onAcknowledge}
      />,
    );
    expect(screen.getByText(/3 negative reviews this week/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Pause" }));
    expect(onToggleRule).toHaveBeenCalledWith("r1", false);
    await user.click(screen.getByRole("button", { name: /acknowledge/i }));
    expect(onAcknowledge).toHaveBeenCalledWith("n1");
  });
});

describe("BackOfBookOptimizer", () => {
  it("shows the score the API returned for the submitted text", async () => {
    const m = mutation({
      mutate: jest.fn((_vars, opts) =>
        opts.onSuccess({ score: 62, improved_text: "Thank you for reading!", tips: ["Keep it short"] }),
      ),
    });
    mockOptimize.mockReturnValue(m);
    const user = userEvent.setup();
    render(<BackOfBookOptimizer />);

    await user.type(screen.getByRole("textbox"), "Please review");
    await user.click(screen.getByRole("button", { name: /generate|better/i }));

    expect(screen.getByText("62/100")).toBeInTheDocument();
    expect(screen.queryByText("42/100")).not.toBeInTheDocument(); // the old client-side "score - 20"
    expect(screen.getByText("Thank you for reading!")).toBeInTheDocument();
    expect(screen.getByText("Keep it short")).toBeInTheDocument();
  });

  it("shows the server's message when AI is not configured (503)", () => {
    mockOptimize.mockReturnValue(
      mutation({
        isError: true,
        error: { response: { status: 503, data: { error: { message: "AI text generation is not configured" } } } },
      }),
    );
    render(<BackOfBookOptimizer />);
    expect(screen.getByRole("alert")).toHaveTextContent("AI text generation is not configured");
  });
});
