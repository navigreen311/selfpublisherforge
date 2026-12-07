/**
 * P-16: the studio renders the real project from the hooks, with empty states,
 * and never the old MOCK_PROJECT / MOCK_VOICES fixtures.
 */
import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";
import * as fs from "fs";
import * as path from "path";

const mutation = () => ({ mutate: jest.fn(), mutateAsync: jest.fn(), isPending: false });

const state: {
  project: unknown;
  isLoading: boolean;
  error: unknown;
  voices: unknown[];
  cost: unknown;
} = { project: undefined, isLoading: false, error: null, voices: [], cost: undefined };

const validateMutate = jest.fn();
const generateMutate = jest.fn();

jest.mock("../hooks", () => ({
  useAudiobookProject: () => ({ data: state.project, isLoading: state.isLoading, error: state.error }),
  useVoices: () => ({ data: state.voices, isLoading: false }),
  useCostEstimate: () => ({ data: state.cost }),
  useAudiobookWebSocket: () => ({ lastEvent: null, connected: false, send: jest.fn() }),
  useGenerateChapter: () => ({ ...mutation(), mutate: generateMutate }),
  useRegenerateChapter: () => mutation(),
  useGenerateAllChapters: () => mutation(),
  usePauseGeneration: () => mutation(),
  useResumeGeneration: () => mutation(),
  useApproveChapter: () => mutation(),
  useMasterAudiobook: () => mutation(),
  useValidateAudiobook: () => ({ ...mutation(), mutate: validateMutate }),
  useUpdateAudiobookProject: () => mutation(),
  useAddPronunciation: () => mutation(),
}));

import { AudiobookStudio } from "../components/AudiobookStudio";

function project(overrides: Record<string, unknown> = {}) {
  return {
    id: "p1",
    org_id: "o1",
    book_id: "b1",
    title: "My Real Audiobook",
    status: "reviewing",
    narrator_voice_id: null,
    output_format: "mp3",
    sample_rate: 44100,
    bit_rate: 192,
    channels: 1,
    target_platform: "acx",
    total_chapters: 2,
    completed_chapters: 0,
    total_duration_seconds: 0,
    estimated_cost: null,
    actual_cost: 0,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
    character_voices: {},
    chapters: [
      {
        id: "c1",
        chapter_number: 1,
        chapter_title: "Opening Night",
        word_count: 3,
        status: "pending",
        duration_seconds: 0,
        audio_url: null,
        source_text: "The curtain rose.",
        quality_metrics: {},
      },
      {
        id: "c2",
        chapter_number: 2,
        chapter_title: "Second Act",
        word_count: 2,
        status: "review",
        duration_seconds: 61,
        audio_url: "s3:///tmp/c2.mp3",
        source_text: "Then silence.",
        quality_metrics: { rms_db: -20.4, peak_db: -3.5 },
      },
    ],
    ...overrides,
  };
}

beforeEach(() => {
  state.project = project();
  state.isLoading = false;
  state.error = null;
  state.voices = [];
  state.cost = undefined;
  validateMutate.mockReset();
  generateMutate.mockReset();
});

describe("AudiobookStudio", () => {
  it("has no MOCK_ fixtures left in the source", () => {
    const src = fs.readFileSync(path.join(__dirname, "..", "components", "AudiobookStudio.tsx"), "utf8");
    expect(src).not.toMatch(/MOCK_PROJECT|MOCK_VOICES/);
  });

  it("renders the project and chapters from the API, not demo data", () => {
    render(<AudiobookStudio projectId="p1" />);
    expect(screen.getByText("My Real Audiobook")).toBeInTheDocument();
    expect(screen.getAllByText("Opening Night").length).toBeGreaterThan(0);
    expect(screen.getByText("Second Act")).toBeInTheDocument();
    expect(screen.queryByText("The Art of Code")).not.toBeInTheDocument();
    expect(screen.queryByText("James Narrator")).not.toBeInTheDocument();
    expect(screen.getByText("The curtain rose.")).toBeInTheDocument();
  });

  it("shows empty states for no chapters and no voices", () => {
    state.project = project({ chapters: [], total_chapters: 0 });
    render(<AudiobookStudio projectId="p1" />);
    expect(screen.getByTestId("chapters-empty")).toBeInTheDocument();
    expect(screen.getByTestId("voices-empty")).toBeInTheDocument();
  });

  it("shows loading and error states", () => {
    state.project = undefined;
    state.isLoading = true;
    const { unmount } = render(<AudiobookStudio projectId="p1" />);
    expect(screen.getByTestId("studio-loading")).toBeInTheDocument();
    unmount();

    state.isLoading = false;
    state.error = new Error("404");
    render(<AudiobookStudio projectId="p1" />);
    expect(screen.getByTestId("studio-error")).toBeInTheDocument();
  });

  it("generates the selected pending chapter through the hook", () => {
    render(<AudiobookStudio projectId="p1" />);
    fireEvent.click(screen.getByText("Generate Audio"));
    expect(generateMutate).toHaveBeenCalledWith({ chapter_id: "c1" });
  });

  it("offers no per-segment regenerate control", () => {
    render(<AudiobookStudio projectId="p1" />);
    fireEvent.click(screen.getByText("Second Act"));
    expect(screen.getByText("Regenerate chapter")).toBeInTheDocument();
    expect(screen.queryByText(/regenerate (this )?segment/i)).not.toBeInTheDocument();
  });

  it("shows a cost estimate's null price as unknown, not $0.00", () => {
    state.cost = { total_cost_usd: null, note: "no price" };
    render(<AudiobookStudio projectId="p1" />);
    expect(screen.getByTestId("studio-cost")).toHaveTextContent("Est. —");
  });

  it("reports an unmeasured ACX run as not validated", () => {
    validateMutate.mockImplementation((_v, opts) =>
      opts.onSuccess({
        passed: false,
        validated: false,
        chapters: [
          {
            chapter_id: "c2",
            chapter_number: 2,
            passed: false,
            validated: false,
            status: "not_validated",
            issues: ["Not validated: the chapter's audio file could not be read, so it was not measured."],
          },
        ],
        summary: { total: 1, passed: 0, failed: 0, not_validated: 1, specs: {} },
      }),
    );
    render(<AudiobookStudio projectId="p1" />);
    fireEvent.click(screen.getByText("Validate ACX"));
    const banner = screen.getByTestId("acx-result");
    expect(banner).toHaveTextContent("not validated");
    expect(banner).not.toHaveTextContent("passed.");
  });
});
