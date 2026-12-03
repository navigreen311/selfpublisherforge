// TypeScript types for cover design module

export type CoverGenre =
  | "romance"
  | "thriller"
  | "mystery"
  | "sci-fi"
  | "fantasy"
  | "horror"
  | "literary-fiction"
  | "nonfiction"
  | "self-help"
  | "business"
  | "childrens"
  | "young-adult"
  | "memoir"
  | "cookbook"
  | "other";

export type CoverStatus = "pending" | "generating" | "completed" | "failed" | "draft" | "edited" | "exported" | "active";

export type CoverPlatform =
  | "amazon-kdp"
  | "ingram-spark"
  | "barnes-noble"
  | "apple-books"
  | "google-play"
  | "custom";

export type CoverFormat = "print" | "ebook" | "audiobook";

export type CoverArtStyle =
  | "photographic"
  | "illustrated"
  | "minimalist"
  | "typography-focused"
  | "abstract"
  | "vintage"
  | "modern"
  | "hand-drawn"
  | "3d-render";

/** Formats the backend exporter can produce. */
export type CoverExportFormat = "jpg" | "png" | "pdf";

export type ABTestStatus = "active" | "ended" | "draft";

export interface CoverDimensions {
  width_px: number;
  height_px: number;
  dpi: number;
  bleed_px: number;
}

/** Editor state as the backend stores it (cover_design.schemas.EditorState). */
export interface CoverEditorState {
  layers: Record<string, unknown>[];
  canvas_dimensions?: { width: number; height: number } | null;
  active_layer_id?: string | null;
  zoom_level?: number;
  history?: Record<string, unknown>[];
  custom_data?: Record<string, unknown>;
}

export interface CoverGenerationParams {
  description?: string;
  reference_images?: string[];
  art_style?: CoverArtStyle;
  trim_size?: string;
  page_count?: number;
  paper_type?: string;
  mood?: string;
  style_keywords?: string[];
  color_palette?: string[];
}

export interface Cover {
  id: string;
  org_id: string;
  book_id: string | null;
  title: string;
  subtitle: string | null;
  author_name: string;
  genre: CoverGenre;
  status: CoverStatus;
  image_url: string | null;
  thumbnail_url: string | null;
  prompt_used: string | null;
  dimensions: CoverDimensions | null;
  platform: CoverPlatform;
  format?: CoverFormat;
  generation_params?: CoverGenerationParams | null;
  parent_cover_id: string | null;
  /** Saved editor state lives at metadata.editor_state. */
  metadata: Record<string, unknown> & { editor_state?: CoverEditorState };
  created_at: string;
  updated_at: string;
  version_label?: string;
  is_active: boolean;
}

export interface CoverTemplate {
  id: string;
  name: string;
  genre: CoverGenre;
  description: string;
  thumbnail_url: string | null;
  dimensions: CoverDimensions;
  font_recommendations: string[];
  layout_guidance: string | null;
  tags: string[];
  art_style?: CoverArtStyle;
}

export interface CoverGenerateRequest {
  book_id?: string;
  title: string;
  subtitle?: string;
  author_name: string;
  genre: CoverGenre;
  description?: string;
  reference_images?: string[];
  format?: CoverFormat;
  variations?: number;
  art_style?: CoverArtStyle;
  trim_size?: string;
  page_count?: number;
  paper_type?: string;
  mood?: string;
  style_keywords?: string[];
  color_palette?: string[];
  platform?: CoverPlatform;
  additional_instructions?: string;
}

export interface CoverVariationRequest {
  variation_count: number;
  variation_type: "style" | "color" | "layout" | "typography";
  instructions?: string;
}

export interface CoverExportRequest {
  format: CoverExportFormat;
  dpi?: number;
  include_bleed?: boolean;
  color_profile?: string;
}

/** The export route answers with the file itself. */
export interface CoverExportResponse {
  blob: Blob;
  filename: string;
}

export interface SaveEditorStateRequest {
  editor_state: CoverEditorState;
}

export interface CoverABTest {
  id: string;
  org_id: string;
  name: string;
  cover_ids: string[];
  status: ABTestStatus;
  share_token: string;
  winner_cover_id: string | null;
  total_votes: number;
  ended_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CreateABTestRequest {
  name: string;
  cover_ids: string[];
}

export interface CastVoteRequest {
  cover_id: string;
  voter_fingerprint?: string;
}

export interface CastVoteResponse {
  success: boolean;
  message: string;
  votes_by_cover: Record<string, number>;
}

export interface EndABTestRequest {
  winner_cover_id?: string;
}

export interface ABTestResults {
  test: CoverABTest;
  votes_by_cover: Record<string, number>;
  covers: Cover[];
  winner: Cover | null;
}

/** Public vote page: GET /api/v1/covers/vote/{share_token}. */
export interface PublicABTest {
  name: string;
  status: ABTestStatus;
  covers: { id: string; title: string; image_url: string | null; thumbnail_url: string | null }[];
}

export interface ColorAnalysis {
  hex_code: string;
  percentage: number;
  name: string | null;
}

export interface CompetitorCoverAnalysis {
  image_url: string | null;
  dominant_colors: ColorAnalysis[];
  text_placement: string | null;
  imagery_style: string | null;
  overall_mood: string | null;
  font_style: string | null;
  effectiveness_score: number | null;
}

export interface CompetitorAnalysisResponse {
  genre: CoverGenre;
  niche_keywords: string[];
  analyses: CompetitorCoverAnalysis[];
  trends: Record<string, unknown>;
  recommendations: string[];
}

export interface CompetitorAnalysisRequest {
  genre: CoverGenre;
  niche_keywords: string[];
  competitor_image_urls?: string[];
  max_results?: number;
}

export interface CoverUpdateRequest {
  title?: string;
  subtitle?: string | null;
  author_name?: string;
  genre?: CoverGenre;
}

export interface DuplicateCoverRequest {
  title?: string;
  author_name?: string;
}

export interface SetActiveCoverRequest {
  cover_id: string;
}
