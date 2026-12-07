/**
 * Q-05: the four specialty calls that had no backend route now have one, and
 * the hooks read what those routes answer (`SuccessResponse`, i.e.
 * `{ data: {...} }`). On main every hook below returned the envelope itself,
 * so `result.actions`, `result.total_changed` and `result.suggestions` were
 * undefined, and fix-rhymes claimed fixes were "applied" when nothing is saved.
 */
import React from "react";
import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

jest.mock("@/lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), delete: jest.fn() },
}));
jest.mock("@/hooks/use-api", () => ({ extractApiError: jest.fn((e: Error) => e.message || "Error") }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));

import { TooltipProvider } from "@/components/ui/tooltip";
import { useAnalyzeFeedback } from "../shared/hooks/useAnalyzeFeedback";
import { ReviewFeedbackPanel } from "../shared/components/ReviewFeedbackPanel";
import { useSyncChanges, useValidation } from "../childrens/components/BilingualEditor";
import { RhymeSection, useFixRhymes } from "../childrens/components/TextAnalysisPanel";

const { api } = jest.requireMock("@/lib/api");
const { toast } = jest.requireMock("sonner");

const BOOKS = "/api/v1/specialty/childrens-books";

function wrapper() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return function W({ children }: { children: React.ReactNode }) {
    return React.createElement(QueryClientProvider, { client: qc }, children);
  };
}

beforeEach(() => jest.clearAllMocks());

// ---------------------------------------------------------------------------
// review-feedback/analyze
// ---------------------------------------------------------------------------

const FEEDBACK_RESULT = {
  book_type: "childrens-books",
  book_id: "b1",
  actions: [
    {
      complaint: "pages thin",
      category: "print_quality",
      suggested_fix: "Switch to premium paper.",
      action: "change_paper_type",
    },
    {
      complaint: "the cover smelled odd",
      category: "unknown",
      suggested_fix: "Review manually.",
      action: "manual_review",
    },
  ],
};

describe("useAnalyzeFeedback", () => {
  it("posts the complaints for one book and returns the unwrapped actions", async () => {
    api.post.mockResolvedValueOnce({ data: { data: FEEDBACK_RESULT } });
    const { result } = renderHook(() => useAnalyzeFeedback(), { wrapper: wrapper() });

    await act(async () => {
      await result.current.mutateAsync({
        complaints: ["pages thin", "the cover smelled odd"],
        book_type: "childrens-books",
        book_id: "b1",
      });
    });

    expect(api.post).toHaveBeenCalledWith("/api/v1/specialty/shared/review-feedback/analyze", {
      complaints: ["pages thin", "the cover smelled odd"],
      book_type: "childrens-books",
      book_id: "b1",
    });
    await waitFor(() => expect(result.current.data).toEqual(FEEDBACK_RESULT));
    expect(toast.success).toHaveBeenCalledWith("Analyzed 2 complaint(s)");
  });
});

describe("ReviewFeedbackPanel", () => {
  it("shows one row per complaint the backend mapped", async () => {
    api.post.mockResolvedValueOnce({ data: { data: FEEDBACK_RESULT } });
    // The app shell provides the TooltipProvider the action buttons need.
    render(
      <TooltipProvider>
        <ReviewFeedbackPanel bookType="childrens-books" bookId="b1" />
      </TooltipProvider>,
      { wrapper: wrapper() }
    );

    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "pages thin\nthe cover smelled odd" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Analyze Feedback/ }));

    expect(await screen.findByText("Switch to premium paper.")).toBeInTheDocument();
    expect(screen.getByText("Review manually.")).toBeInTheDocument();
    expect(api.post.mock.calls[0][1]).toEqual({
      complaints: ["pages thin", "the cover smelled odd"],
      book_type: "childrens-books",
      book_id: "b1",
    });
  });
});

// ---------------------------------------------------------------------------
// validate-translation and sync-translations (BilingualEditor)
// ---------------------------------------------------------------------------

describe("BilingualEditor hooks", () => {
  it("useValidation reads the unwrapped validation", async () => {
    const validation = {
      book_id: "b1",
      target_language: "es",
      is_bilingual: true,
      valid: false,
      original_readability: 88,
      translated_readability: 74,
      page_count_match: true,
      issues: [{ type: "missing_translation", page: 2, message: "Page 2 has no translation." }],
    };
    api.get.mockResolvedValueOnce({ data: { data: validation } });

    const { result } = renderHook(() => useValidation("b1"), { wrapper: wrapper() });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(api.get).toHaveBeenCalledWith(`${BOOKS}/b1/validate-translation`);
    expect(result.current.data).toEqual(validation);
  });

  it("useSyncChanges reports how many pages were re-translated", async () => {
    const sync = {
      book_id: "b1",
      target_language: "es",
      changed_pages: [1],
      unchanged_pages: [2],
      total_changed: 1,
      pages: [],
    };
    api.post.mockResolvedValueOnce({ data: { data: sync } });

    const { result } = renderHook(() => useSyncChanges("b1"), { wrapper: wrapper() });
    await act(async () => {
      await result.current.mutateAsync();
    });

    expect(api.post).toHaveBeenCalledWith(`${BOOKS}/b1/sync-translations`);
    await waitFor(() => expect(result.current.data).toEqual(sync));
    expect(toast.success).toHaveBeenCalledWith("Re-translated 1 modified page(s)");
  });
});

// ---------------------------------------------------------------------------
// fix-rhymes (TextAnalysisPanel)
// ---------------------------------------------------------------------------

const SUGGESTION = {
  page_number: 3,
  original: "Up in the sky so blue\nThe end",
  fixed_text: "Up in the sky so blue\nThe birds sang something new",
  pattern: null,
  issues: ["Meter inconsistency"],
};

describe("fix-rhymes", () => {
  it("useFixRhymes returns suggestions and does not claim anything was applied", async () => {
    const fix = {
      book_id: "b1",
      pages_checked: 4,
      pages_with_issues: 1,
      suggestions: [SUGGESTION],
      fixed_text: SUGGESTION.fixed_text,
      applied: false,
    };
    api.post.mockResolvedValueOnce({ data: { data: fix } });

    const { result } = renderHook(() => useFixRhymes("b1"), { wrapper: wrapper() });
    await act(async () => {
      await result.current.mutateAsync();
    });

    expect(api.post).toHaveBeenCalledWith(`${BOOKS}/b1/fix-rhymes`);
    await waitFor(() => expect(result.current.data).toEqual(fix));
    expect(toast.success).toHaveBeenCalledWith("Rhyme suggestions ready for 1 page(s)");
    expect(toast.success).not.toHaveBeenCalledWith(expect.stringMatching(/applied/i));
  });

  it("RhymeSection shows each suggestion beside the original, marked as not saved", () => {
    render(
      <RhymeSection
        rhyme={{ pattern: null, detected_scheme: "ABCD", issues: ["Meter inconsistency"] }}
        onFixRhymes={jest.fn()}
        isFixing={false}
        suggestions={[SUGGESTION]}
      />
    );

    const block = screen.getByTestId("rhyme-suggestions");
    expect(block).toHaveTextContent("Nothing has been changed in your book.");
    expect(block).toHaveTextContent("Page 3");
    expect(block).toHaveTextContent("The birds sang something new");
    expect(screen.getByRole("button", { name: /AI Suggest Rhyme Fixes/ })).toBeEnabled();
  });
});
