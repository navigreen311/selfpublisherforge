import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPatch = jest.fn();

jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    patch: (...args: unknown[]) => mockPatch(...args),
    delete: jest.fn(),
  },
}));

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));

jest.mock("@/modules/writing/hooks", () => ({
  useBooks: () => ({ data: [{ id: "book-1", title: "Book One", status: "draft" }] }),
}));

import { ISBNsTab, isValidISBN13 } from "../ISBNsTab";

const ROW = {
  id: "isbn-1",
  isbn: "9780306406157",
  format: "print",
  status: "assigned",
  book_id: "book-1",
  book_title: "Book One",
  notes: null,
  created_at: "2026-12-03T00:00:00Z",
  updated_at: "2026-12-03T00:00:00Z",
};

function renderTab() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ISBNsTab />
    </QueryClientProvider>,
  );
}

describe("ISBNsTab", () => {
  beforeEach(() => {
    mockGet.mockReset();
    mockPost.mockReset();
    mockPatch.mockReset();
    mockGet.mockResolvedValue({ data: [ROW] });
  });

  it("lists the ISBNs from the backend", async () => {
    renderTab();
    expect(await screen.findByText("9780306406157")).toBeInTheDocument();
    expect(mockGet).toHaveBeenCalledWith("/api/v1/publishing/isbns");
    const row = screen.getByText("9780306406157").closest("tr") as HTMLElement;
    expect(within(row).getByText("Book One")).toBeInTheDocument();
    expect(within(row).getByText("In Use")).toBeInTheDocument();
  });

  it("adds an ISBN through POST /publishing/isbns", async () => {
    mockPost.mockResolvedValue({ data: { ...ROW, id: "isbn-2", isbn: "9781861978769", status: "available" } });
    renderTab();
    await screen.findByText("9780306406157");
    await userEvent.click(screen.getByRole("button", { name: "Add ISBN" }));
    await userEvent.type(screen.getByLabelText("ISBN (13 digits)"), "9781861978769");
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add ISBN" }));

    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith("/api/v1/publishing/isbns", {
        isbn: "9781861978769",
        format: "print",
        book_id: null,
      }),
    );
  });

  it("rejects a bad check digit before calling the backend", async () => {
    renderTab();
    await screen.findByText("9780306406157");
    await userEvent.click(screen.getByRole("button", { name: "Add ISBN" }));
    await userEvent.type(screen.getByLabelText("ISBN (13 digits)"), "9780306406158");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Add ISBN" }));
    expect(await screen.findByText(/check digit did not match/i)).toBeInTheDocument();
    expect(mockPost).not.toHaveBeenCalled();
  });

  it("retires through PATCH /publishing/isbns/{id}", async () => {
    mockPatch.mockResolvedValue({ data: { ...ROW, status: "retired" } });
    renderTab();
    await screen.findByText("9780306406157");
    await userEvent.click(screen.getByRole("button", { name: "Retire" }));
    await waitFor(() =>
      expect(mockPatch).toHaveBeenCalledWith("/api/v1/publishing/isbns/isbn-1", { status: "retired" }),
    );
  });

  it("validates ISBN-13 check digits", () => {
    expect(isValidISBN13("9780306406157")).toBe(true);
    expect(isValidISBN13("9780306406158")).toBe(false);
    expect(isValidISBN13("978030640615")).toBe(false);
  });
});
