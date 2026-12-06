import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mockGet = jest.fn();
const mockPost = jest.fn();

jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    patch: jest.fn(),
    delete: jest.fn(),
  },
}));

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));

import { ExportWizard } from "../ExportWizard";

const CHAPTERS = [{ title: "Chapter 1", content: "Once upon a time there was a book.", order: 1 }];

function report(overall: "passed" | "warnings" | "failed") {
  const failed = overall === "failed";
  return {
    id: "val-1",
    overall_status: overall,
    total_errors: failed ? 1 : 0,
    total_warnings: overall === "warnings" ? 1 : 0,
    created_at: "2026-12-03T00:00:00Z",
    results: [
      {
        validation_type: "ebook",
        status: overall,
        checked_at: "2026-12-03T00:00:00Z",
        metadata: {},
        issues: failed
          ? [{ severity: "error", rule: "ebook_toc", message: "Ebook has no table of contents" }]
          : [],
      },
    ],
  };
}

const JOB = {
  id: "exp-1",
  book_id: "book-1",
  format: "epub",
  file_url: "/api/v1/publishing/exports/exp-1/download",
  file_size_bytes: 2048,
  page_count: null,
  created_at: "2026-12-03T00:00:00Z",
  message: "EPUB export completed",
};

function renderWizard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ExportWizard bookId="book-1" bookTitle="My Book" chapters={CHAPTERS} />
    </QueryClientProvider>,
  );
}

async function goToReview() {
  for (let i = 0; i < 3; i++) {
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
  }
}

function postedUrls(): string[] {
  return mockPost.mock.calls.map((call) => call[0] as string);
}

describe("ExportWizard KDP pre-flight", () => {
  beforeEach(() => {
    mockGet.mockReset();
    mockPost.mockReset();
    mockGet.mockImplementation((url: string) => {
      if (url === "/api/v1/publishing/templates") return Promise.resolve({ data: [] });
      if (url === "/api/v1/publishing/exports/exp-1/download") {
        return Promise.resolve({
          data: { download_url: "https://signed.example/x", expires_in: 900, filename: "My_Book.epub" },
        });
      }
      return Promise.resolve({ data: { ...JOB, status: "completed" } });
    });
  });

  it("runs the pre-flight before the export and shows its results", async () => {
    mockPost.mockImplementation((url: string) => {
      if (url === "/api/v1/publishing/validate") return Promise.resolve({ data: report("passed") });
      return Promise.resolve({ data: { ...JOB, status: "completed" } });
    });
    renderWizard();
    await goToReview();
    await userEvent.click(screen.getByRole("button", { name: /check & generate epub/i }));

    await waitFor(() => expect(postedUrls()).toEqual(["/api/v1/publishing/validate", "/api/v1/publishing/export/epub"]));
    const [, body] = mockPost.mock.calls[0];
    expect(body.ebook_validation).toBeDefined();
    expect(body.compliance_scan.title).toBe("My Book");
    expect(await screen.findByTestId("preflight-report")).toHaveTextContent("KDP pre-flight: Passed");
    expect(await screen.findByRole("button", { name: "Download EPUB" })).toBeInTheDocument();
  });

  it("does not export when the pre-flight fails", async () => {
    mockPost.mockResolvedValue({ data: report("failed") });
    renderWizard();
    await goToReview();
    await userEvent.click(screen.getByRole("button", { name: /check & generate epub/i }));

    const panel = await screen.findByTestId("preflight-report");
    expect(panel).toHaveTextContent("Failed");
    expect(panel).toHaveTextContent("Ebook has no table of contents");
    expect(postedUrls()).toEqual(["/api/v1/publishing/validate"]);
  });

  it("downloads through the authenticated route's signed link", async () => {
    const open = jest.spyOn(window, "open").mockImplementation(() => null);
    mockPost.mockImplementation((url: string) =>
      Promise.resolve({ data: url.endsWith("/validate") ? report("warnings") : { ...JOB, status: "completed" } }),
    );
    renderWizard();
    await goToReview();
    await userEvent.click(screen.getByRole("button", { name: /check & generate epub/i }));
    await userEvent.click(await screen.findByRole("button", { name: "Download EPUB" }));

    await waitFor(() => expect(mockGet).toHaveBeenCalledWith("/api/v1/publishing/exports/exp-1/download"));
    await waitFor(() => expect(open).toHaveBeenCalledWith("https://signed.example/x", "_blank", "noopener"));
    open.mockRestore();
  });

  it("follows a queued export until it completes", async () => {
    mockPost.mockImplementation((url: string) =>
      Promise.resolve({ data: url.endsWith("/validate") ? report("passed") : { ...JOB, status: "processing" } }),
    );
    renderWizard();
    await goToReview();
    await userEvent.click(screen.getByRole("button", { name: /check & generate epub/i }));

    await waitFor(() => expect(mockGet).toHaveBeenCalledWith("/api/v1/publishing/exports/exp-1"));
    expect(await screen.findByRole("button", { name: "Download EPUB" })).toBeInTheDocument();
  });
});
