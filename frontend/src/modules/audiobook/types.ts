// Audiobook module types
// Chapter audio statuses for the generation pipeline
export type ChapterAudioStatus =
  | "pending"
  | "preprocessing"
  | "generating"
  | "post_processing"
  | "review"
  | "approved"
  | "failed";

export interface QualityMetrics {
  naturalness_score?: number;
  clarity_score?: number;
  pace_consistency?: number;
  pronunciation_accuracy?: number;
  rms_db?: number;
  peak_db?: number;
}

export interface AudioEdit {
  id: string;
  segment_index: number;
  original_text: string;
  edited_text?: string;
  edit_type: "regenerate" | "trim" | "replace" | "insert_pause";
  status: "pending" | "processing" | "complete" | "failed";
  created_at: string;
}

export interface SentenceTiming {
  index: number;
  text: string;
  start_time: number;
  end_time: number;
}

export interface AudiobookChapter {
  id: string;
  audiobook_project_id: string;
  chapter_id?: string;
  chapter_number: number;
  chapter_title?: string;
  source_text: string;
  word_count: number;
  status: ChapterAudioStatus;
  voice_id?: string;
  ssml_text?: string;
  audio_url?: string;
  waveform_data?: { peaks: number[]; duration: number };
  duration_seconds: number;
  file_size_bytes: number;
  quality_metrics: QualityMetrics;
  review_notes?: string;
  audio_edits: AudioEdit[];
  sentence_timings?: SentenceTiming[];
  cost_usd: number;
}

export type AudiobookProjectStatus =
  | "draft"
  | "configuring"
  | "generating"
  | "recording"
  | "reviewing"
  | "mastering"
  | "mastered"
  | "exporting"
  | "complete"
  | "completed"
  | "archived";

// Shape of ProjectResponse (backend/app/modules/audiobook/schemas_extended.py)
export interface AudiobookProject {
  id: string;
  org_id: string;
  book_id: string;
  title: string | null;
  status: AudiobookProjectStatus;
  narrator_voice_id?: string | null;
  output_format: string;
  sample_rate: number;
  bit_rate: number;
  channels: number;
  target_platform: string;
  total_chapters: number;
  completed_chapters: number;
  total_duration_seconds: number;
  estimated_cost?: number | null;
  actual_cost: number;
  created_at: string;
  updated_at: string;
}

// ChapterSummary in ProjectDetailResponse
export interface AudiobookChapterSummary {
  id: string;
  chapter_number: number;
  chapter_title?: string | null;
  word_count: number;
  status: ChapterAudioStatus;
  duration_seconds: number;
  audio_url?: string | null;
  source_text?: string | null;
  quality_metrics?: Record<string, number | null> | null;
  review_notes?: string | null;
}

// ProjectDetailResponse
export interface AudiobookProjectDetail extends AudiobookProject {
  character_voices?: Record<string, string> | null;
  narration_style?: Record<string, unknown> | null;
  master_audio_url?: string | null;
  cover_audio_url?: string | null;
  settings?: Record<string, unknown> | null;
  chapters: AudiobookChapterSummary[];
}

// List item for audiobook projects overview/dashboard
export interface AudiobookProjectListItem {
  id: string;
  title: string;
  chapter_count: number;
  total_duration: number; // seconds
  narrator_name?: string;
  narrator_voice?: string;
  status: AudiobookProjectStatus;
  progress_percent: number; // 0-100
  cost_spent: number; // USD
  cost_budget?: number; // USD
  created_at: string;
}

export interface Voice {
  id: string;
  name: string;
  provider: string;
  gender: string;
  language: string;
  preview_url?: string;
  sample_url?: string | null;
  accent?: string;
  cost_tier?: string;
  cost_per_minute?: number;
}

export interface GenerationJob {
  id: string;
  audiobook_project_id: string;
  chapter_id?: string;
  job_type: string;
  status: string;
  priority: number;
  provider?: string;
  input_params: Record<string, unknown>;
  output: Record<string, unknown>;
  error_message?: string;
  retry_count: number;
  max_retries: number;
  started_at?: string;
  completed_at?: string;
  cost_usd: number;
  celery_task_id?: string;
  created_at: string;
}

// CostEstimateResponse: cost is null when the voice has no price (note says why)
export interface CostEstimate {
  project_id: string;
  total_word_count: number;
  words_per_minute: number;
  estimated_duration_minutes: number;
  voice_id?: string | null;
  voice_name?: string | null;
  provider?: string | null;
  cost_per_minute?: number | null;
  total_cost_usd?: number | null;
  per_chapter: {
    chapter_id: string;
    chapter_number: number;
    word_count: number;
    estimated_minutes: number;
    cost_usd?: number | null;
  }[];
  note?: string | null;
}

export type ACXChapterStatus = "passed" | "failed" | "no_audio" | "not_validated";

// ACXValidationResponse. `validated` is false when any chapter could not be
// measured; `passed` is true only when every chapter was measured and passed.
export interface ACXValidationResult {
  passed: boolean;
  validated: boolean;
  chapters: {
    chapter_id: string;
    chapter_number: number;
    passed: boolean;
    validated: boolean;
    status: ACXChapterStatus;
    issues: string[];
  }[];
  summary: {
    total: number;
    passed: number;
    failed: number;
    not_validated: number;
    specs: Record<string, string>;
  };
}

export interface AudiobookStats {
  total_projects: number;
  in_progress: number;
  completed: number;
  total_duration: number; // seconds
}

export interface PronunciationEntry {
  id: string;
  org_id: string;
  audiobook_project_id?: string;
  word: string;
  phonetic: string;
  ssml_phoneme?: string;
  audio_sample_url?: string;
  context?: string;
  active: boolean;
  created_at: string;
}

export interface AudiobookWSEvent {
  type: string;
  chapter_id: string;
  percent: number;
  stage: string;
  [key: string]: unknown;
}

export interface CreateAudiobookProjectPayload {
  title?: string;
  project_id?: string;
  book_id?: string;
  voice_id?: string;
  author?: string;
  narrator?: string;
  target_platform?: string;
  output_format?: string;
  sample_rate?: number;
  bit_rate?: number;
  channels?: number;
  narration_style?: {
    pacing?: number;
    paragraph_pause?: number;
    chapter_pause?: number;
    emphasis?: string;
  };
  narration_speed?: number;
  budget_limit?: number;
}

// WizardCreateRequest (POST /audiobooks/projects/create-from-wizard)
export interface AudiobookWizardCreateRequest {
  manuscript_id: string;
  voice_id: string;
  tier: "free" | "standard" | "premium";
  platform?: "acx" | "findaway" | "authors_republic" | "generic";
  speed?: number; // 0.5 - 2.0
  style?: string;
  budget?: number;
  title?: string;
}

export interface NarrationStyle {
  pacing?: number;
  paragraph_pause?: number;
  chapter_pause?: number;
  emphasis?: string;
}

export interface UpdateAudiobookProjectPayload {
  title?: string;
  narrator_voice_id?: string;
  character_voices?: Record<string, string>;
  output_format?: string;
  sample_rate?: number;
  bit_rate?: number;
  channels?: number;
  target_platform?: string;
  narration_style?: NarrationStyle;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  page: number;
  per_page: number;
}
