/**
 * P-14: the cover editor's Save persists through the backend (on main it was
 * setTimeout + console.log), it loads the saved state back, and Export
 * downloads a real file. CompetitorCovers labels vision-model fields as
 * unavailable instead of showing results.
 */
import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";

const mockSave = jest.fn();
const mockExport = jest.fn();
const mockAnalyze = jest.fn();
let mockAnalysis: unknown = undefined;
const savedState = {
  layers: [
    {
      id: "text-1", type: "text", x: 0, y: 0, width: 10, height: 10, rotation: 0,
      opacity: 1, locked: false, visible: true, zIndex: 0, properties: { text: "Saved title" },
    },
  ],
  canvas_dimensions: { width: 1600, height: 2400 },
  custom_data: { background: { type: "color", value: "#000000" } },
};

jest.mock("@/modules/cover-design/hooks", () => ({
  useCover: () => ({
    data: { id: "c1", title: "My Cover", metadata: { editor_state: savedState } },
    isPending: false,
    error: null,
  }),
  useSaveCoverEditorState: () => ({ mutate: mockSave, isPending: false, isSuccess: false, isError: false }),
  useExportCover: () => ({ mutate: mockExport, isPending: false, isError: false }),
  useAnalyzeCompetitors: () => ({ mutate: mockAnalyze, data: mockAnalysis, isPending: false }),
}));

jest.mock("@/hooks/use-translations", () => ({
  useTranslations: () => (key: string, values?: Record<string, unknown>) =>
    values ? `${key}:${JSON.stringify(values)}` : key,
}));

jest.mock("next/navigation", () => ({
  useRouter: () => ({ back: jest.fn(), push: jest.fn() }),
  useParams: () => ({ id: "c1" }),
}));

jest.mock("@/modules/cover-design/components/CoverEditor", () => ({
  CoverEditor: ({ initialState }: { initialState: { objects: { id: string }[] } }) => (
    <div data-testid="canvas">{initialState.objects.map((o) => o.id).join(",")}</div>
  ),
}));
jest.mock("@/modules/cover-design/components/EditorToolbar", () => ({ EditorToolbar: () => null }));
jest.mock("@/modules/cover-design/components/PropertiesPanel", () => ({ PropertiesPanel: () => null }));
jest.mock("@/modules/cover-design/components/LayersPanel", () => ({ LayersPanel: () => null }));

import CoverDetailPage from "../[id]/page";
import { CompetitorCovers } from "@/modules/cover-design/components/CompetitorCovers";

beforeEach(() => {
  jest.clearAllMocks();
  mockAnalysis = undefined;
});

describe("Cover editor page", () => {
  it("loads the saved editor state onto the canvas", () => {
    render(<CoverDetailPage />);
    expect(screen.getByTestId("canvas")).toHaveTextContent("text-1");
  });

  it("Save sends the editor state to the backend", () => {
    const log = jest.spyOn(console, "log").mockImplementation(() => {});
    render(<CoverDetailPage />);
    fireEvent.click(screen.getByRole("button", { name: /editor.save/ }));
    expect(mockSave).toHaveBeenCalledWith({ editor_state: savedState });
    expect(log).not.toHaveBeenCalled();
    log.mockRestore();
  });

  it("Export offers png/jpg/pdf and calls the export route", () => {
    render(<CoverDetailPage />);
    fireEvent.click(screen.getByRole("button", { name: /editor.export/ }));
    fireEvent.click(screen.getByRole("menuitem", { name: "PDF" }));
    expect(mockExport).toHaveBeenCalledWith({ format: "pdf" }, expect.any(Object));
  });
});

describe("CompetitorCovers", () => {
  it("sends the pasted image URLs and says vision analysis is unavailable", () => {
    render(<CompetitorCovers />);
    expect(screen.getByTestId("vision-unavailable")).toHaveTextContent("competitor.visionUnavailable");
    fireEvent.change(screen.getByPlaceholderText("competitor.keywordsPlaceholder"), {
      target: { value: "noir, detective" },
    });
    fireEvent.change(screen.getByLabelText("competitor.imageUrlsLabel"), {
      target: { value: "https://a.example/1.jpg\n\nhttps://a.example/2.jpg" },
    });
    fireEvent.click(screen.getByRole("button", { name: /competitor.analyze/ }));
    expect(mockAnalyze).toHaveBeenCalledWith({
      niche_keywords: ["noir", "detective"],
      genre: "other",
      competitor_image_urls: ["https://a.example/1.jpg", "https://a.example/2.jpg"],
      max_results: 12,
    });
  });

  it("labels typography, layout, style and score as unavailable when null", () => {
    mockAnalysis = {
      genre: "other",
      niche_keywords: ["noir"],
      analyses: [
        {
          image_url: null,
          dominant_colors: [],
          text_placement: null,
          imagery_style: null,
          overall_mood: "dark",
          font_style: null,
          effectiveness_score: null,
        },
      ],
      trends: {},
      recommendations: [],
    };
    render(<CompetitorCovers />);
    expect(screen.getAllByText("competitor.unavailable")).toHaveLength(4);
    expect(screen.queryByText(/%$/)).not.toBeInTheDocument();
  });
});
