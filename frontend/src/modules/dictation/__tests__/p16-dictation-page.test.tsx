/**
 * P-16: the dictation module is mounted at /dictation and driven by its hooks.
 */
import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";

jest.mock("sonner", () => ({
  toast: { success: jest.fn(), error: jest.fn(), info: jest.fn(), warning: jest.fn() },
}));

const mutation = () => ({ mutate: jest.fn(), mutateAsync: jest.fn(), isPending: false, data: undefined });

const mockState: {
  sessions: unknown[];
  session: unknown;
  refineTextData: unknown;
} = { sessions: [], session: undefined, refineTextData: undefined };

const mockCreateSession = jest.fn();
const mockRefineSession = jest.fn();
const mockUseDictationSessions = jest.fn();
const mockConnect = jest.fn();

jest.mock("../hooks", () => ({
  useDictationSessions: (...args: unknown[]) => {
    mockUseDictationSessions(...args);
    return { data: { sessions: mockState.sessions, total: mockState.sessions.length }, isLoading: false, error: null };
  },
  useDictationSession: () => ({ data: mockState.session }),
  useCreateDictationSession: () => ({ ...mutation(), mutate: mockCreateSession }),
  useUpdateDictationSession: () => mutation(),
  useRefineSession: () => ({ ...mutation(), mutate: mockRefineSession }),
  useRefineText: () => ({ ...mutation(), data: mockState.refineTextData }),
  useDictationCommands: () => ({ data: [] }),
  useCreateDictationCommand: () => mutation(),
  useDeleteDictationCommand: () => mutation(),
  useDictationSettings: () => ({ data: { voice_language: "en" } }),
  useUpdateDictationSettings: () => mutation(),
  useDictation: () => ({
    isRecording: false,
    isPaused: false,
    connected: false,
    partialText: "",
    finalTexts: [],
    fullTranscript: "",
    voiceCommand: null,
    metrics: null,
    error: null,
    connect: mockConnect,
    disconnect: jest.fn(),
    startRecording: jest.fn(),
    stopRecording: jest.fn(),
    pauseRecording: jest.fn(),
    resumeRecording: jest.fn(),
    clearTranscript: jest.fn(),
  }),
}));

import DictationPage from "@/app/(dashboard)/dictation/page";

beforeEach(() => {
  mockState.sessions = [];
  mockState.session = undefined;
  mockState.refineTextData = undefined;
  mockCreateSession.mockReset();
  mockRefineSession.mockReset();
  mockUseDictationSessions.mockReset();
  mockConnect.mockReset();
});

describe("/dictation page", () => {
  it("renders the dictation workspace with its translated heading", () => {
    render(<DictationPage />);
    expect(screen.getByTestId("dictation-workspace")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Dictation" })).toBeInTheDocument();
    expect(mockUseDictationSessions).toHaveBeenCalled();
  });

  it("shows an empty state when there are no sessions", () => {
    render(<DictationPage />);
    expect(screen.getByTestId("sessions-empty")).toHaveTextContent("No dictation sessions yet");
  });

  it("lists sessions from the API and starts a new one through the hook", () => {
    mockState.sessions = [
      { id: "s1", title: "Chapter 3 notes", status: "ended", word_count: 120, duration_seconds: 60, refinement_applied: false, created_at: "" },
    ];
    render(<DictationPage />);
    expect(screen.getByText("Chapter 3 notes")).toBeInTheDocument();
    expect(screen.getByText("120 words")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /New session/ }));
    expect(mockCreateSession).toHaveBeenCalledWith({ language: "en" }, expect.any(Object));
  });

  it("refines a saved transcript and says when only basic cleanup ran", () => {
    mockState.sessions = [
      { id: "s1", title: "Notes", status: "ended", word_count: 3, duration_seconds: 5, refinement_applied: false, created_at: "" },
    ];
    mockState.session = {
      id: "s1",
      status: "ended",
      raw_transcript: "um hello world",
      refinement_applied: false,
    };
    mockRefineSession.mockImplementation((_vars, opts) =>
      opts.onSuccess({
        refined_text: "Hello world",
        original_length: 3,
        refined_length: 2,
        refinement_method: "regex_fallback",
        ai_refined: false,
        style_applied: false,
        notice: "AI refinement is not configured on this server (no LLM API key).",
        diff: [
          { type: "removed", rawText: "um", refinedText: "" },
          { type: "changed", rawText: "hello world", refinedText: "Hello world" },
        ],
      }),
    );

    render(<DictationPage />);
    fireEvent.click(screen.getByText("Notes"));
    expect(screen.getByTestId("saved-transcript")).toHaveTextContent("um hello world");

    fireEvent.click(screen.getByRole("button", { name: "Refine transcript" }));
    expect(mockRefineSession).toHaveBeenCalledWith({ id: "s1", request: {} }, expect.any(Object));
    const notice = screen.getByTestId("refine-notice");
    expect(notice).toHaveTextContent("Basic cleanup only.");
    expect(notice).toHaveTextContent("not configured");
  });

  it("does not open a socket for an ended session", () => {
    mockState.sessions = [
      { id: "s1", title: "Done", status: "ended", word_count: 0, duration_seconds: 0, refinement_applied: false, created_at: "" },
    ];
    mockState.session = { id: "s1", status: "ended", raw_transcript: "", refinement_applied: false };
    render(<DictationPage />);
    fireEvent.click(screen.getByText("Done"));
    expect(mockConnect).not.toHaveBeenCalled();
  });
});
