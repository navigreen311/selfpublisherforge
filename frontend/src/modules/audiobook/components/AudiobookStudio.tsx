"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";
import { Label } from "@/components/ui/label";
import {
  Play,
  Pause,
  SkipBack,
  SkipForward,
  Volume2,
  VolumeX,
  Loader2,
  CheckCircle2,
  AlertCircle,
  Clock,
  CircleDot,
  Mic,
  Wand2,
  Shield,
  RefreshCw,
  Plus,
  BookOpen,
  Settings,
  Users,
  FileAudio,
  PauseCircle,
  PlayCircle,
  Disc3,
  ThumbsUp,
  MessageSquareWarning,
  type LucideIcon,
} from "lucide-react";
import {
  useAudiobookProject,
  useVoices,
  useCostEstimate,
  useGenerateChapter,
  useRegenerateChapter,
  useGenerateAllChapters,
  usePauseGeneration,
  useResumeGeneration,
  useApproveChapter,
  useMasterAudiobook,
  useValidateAudiobook,
  useUpdateAudiobookProject,
  useAddPronunciation,
  useAudiobookWebSocket,
} from "../hooks";
import type {
  ACXValidationResult,
  AudiobookChapterSummary,
  AudiobookProjectDetail,
  ChapterAudioStatus,
  CostEstimate,
  Voice,
} from "../types";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function formatDuration(seconds: number): string {
  if (!seconds || seconds <= 0) return "--:--";
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = Math.floor(seconds % 60);
  if (h > 0) return `${h}:${m.toString().padStart(2, "0")}:${s.toString().padStart(2, "0")}`;
  return `${m}:${s.toString().padStart(2, "0")}`;
}

function formatCost(cost: number | null | undefined): string {
  if (cost === null || cost === undefined || Number.isNaN(Number(cost))) return "—";
  return `$${Number(cost).toFixed(2)}`;
}

function splitSentences(text: string): string[] {
  return text.split(/(?<=[.!?])\s+/).filter((s) => s.trim().length > 0);
}

const STATUS_CONFIG: Record<ChapterAudioStatus, { icon: LucideIcon; color: string; label: string; spin?: boolean }> = {
  pending: { icon: CircleDot, color: "text-muted-foreground", label: "Pending" },
  preprocessing: { icon: Loader2, color: "text-blue-500", label: "Queued", spin: true },
  generating: { icon: Loader2, color: "text-blue-500", label: "Generating", spin: true },
  post_processing: { icon: Loader2, color: "text-blue-500", label: "Processing", spin: true },
  review: { icon: Clock, color: "text-yellow-500", label: "Review" },
  approved: { icon: CheckCircle2, color: "text-green-500", label: "Approved" },
  failed: { icon: AlertCircle, color: "text-red-500", label: "Failed" },
};

function statusConfig(status: string) {
  return STATUS_CONFIG[status as ChapterAudioStatus] ?? STATUS_CONFIG.pending;
}

const IN_FLIGHT: string[] = ["preprocessing", "generating", "post_processing"];
const PAUSABLE: string[] = ["generating", "configuring", "reviewing"];

const PROJECT_STATUS_VARIANT: Record<string, "default" | "secondary" | "destructive" | "outline"> = {
  draft: "secondary",
  configuring: "secondary",
  generating: "default",
  reviewing: "outline",
  mastering: "default",
  complete: "secondary",
};

const PLATFORMS = [
  { value: "acx", label: "ACX / Audible" },
  { value: "findaway", label: "Findaway Voices" },
  { value: "authors_republic", label: "Authors Republic" },
  { value: "generic", label: "Generic" },
];

const SAMPLE_RATES = [22050, 44100, 48000];

const QUALITY_LABELS: Record<string, string> = {
  rms_db: "RMS",
  peak_db: "Peak",
  noise_floor_db: "Noise floor",
};

// ---------------------------------------------------------------------------
// Top bar
// ---------------------------------------------------------------------------

interface TopBarProps {
  project: AudiobookProjectDetail;
  cost?: CostEstimate;
  onRename: (title: string) => void;
  onGenerateAll: () => void;
  onPause: () => void;
  onResume: () => void;
  onMaster: () => void;
  onValidate: () => void;
  busy: { generateAll: boolean; pause: boolean; resume: boolean; master: boolean; validate: boolean };
}

function TopBar({
  project,
  cost,
  onRename,
  onGenerateAll,
  onPause,
  onResume,
  onMaster,
  onValidate,
  busy,
}: TopBarProps) {
  const [editingTitle, setEditingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState(project.title ?? "");
  const chapters = project.chapters ?? [];
  const approved = chapters.filter((c) => c.status === "approved").length;
  const progressPct = chapters.length > 0 ? (approved / chapters.length) * 100 : 0;
  const hasPending = chapters.some((c) => c.status === "pending");
  const allApproved = chapters.length > 0 && approved === chapters.length;
  const title = project.title || "Untitled audiobook";

  const commitTitle = () => {
    setEditingTitle(false);
    const next = titleDraft.trim();
    if (next && next !== project.title) onRename(next);
  };

  return (
    <div className="h-16 border-b flex items-center gap-4 px-4 bg-background shrink-0">
      <div className="flex items-center gap-2 min-w-0">
        <BookOpen className="h-5 w-5 text-primary shrink-0" />
        {editingTitle ? (
          <input
            type="text"
            aria-label="Project title"
            value={titleDraft}
            onChange={(e) => setTitleDraft(e.target.value)}
            onBlur={commitTitle}
            onKeyDown={(e) => e.key === "Enter" && commitTitle()}
            autoFocus
            className="text-lg font-semibold bg-transparent border-b border-primary outline-none min-w-0"
          />
        ) : (
          <h1
            className="text-lg font-semibold truncate cursor-pointer hover:text-primary transition-colors"
            onClick={() => {
              setTitleDraft(project.title ?? "");
              setEditingTitle(true);
            }}
            title="Click to edit"
          >
            {title}
          </h1>
        )}
        <Badge variant={PROJECT_STATUS_VARIANT[project.status] ?? "secondary"}>{project.status}</Badge>
      </div>

      <div className="flex items-center gap-2 min-w-[200px]">
        <Progress value={progressPct} className="h-2 flex-1" />
        <span className="text-xs text-muted-foreground whitespace-nowrap">
          {approved}/{chapters.length} chapters
        </span>
      </div>

      <div className="hidden lg:flex items-center gap-4 text-sm text-muted-foreground">
        <span className="flex items-center gap-1">
          <Clock className="h-3.5 w-3.5" />
          {formatDuration(project.total_duration_seconds)}
        </span>
        <span className="flex items-center gap-1" title={cost?.note ?? undefined} data-testid="studio-cost">
          Est. {formatCost(cost?.total_cost_usd)} / Actual {formatCost(project.actual_cost)}
        </span>
      </div>

      <div className="flex-1" />

      <div className="flex items-center gap-2">
        <Button variant="outline" size="sm" onClick={onGenerateAll} disabled={!hasPending || busy.generateAll}>
          {busy.generateAll ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Wand2 className="h-4 w-4 mr-1" />}
          Generate All
        </Button>
        {PAUSABLE.includes(project.status) ? (
          <Button variant="outline" size="sm" onClick={onPause} disabled={busy.pause}>
            <PauseCircle className="h-4 w-4 mr-1" />
            Pause
          </Button>
        ) : project.status === "draft" ? (
          <Button variant="outline" size="sm" onClick={onResume} disabled={busy.resume}>
            <PlayCircle className="h-4 w-4 mr-1" />
            Resume
          </Button>
        ) : null}
        <Button
          variant="outline"
          size="sm"
          onClick={onMaster}
          disabled={!allApproved || busy.master}
          title={allApproved ? undefined : "Approve every chapter before mastering"}
        >
          <Disc3 className="h-4 w-4 mr-1" />
          Master
        </Button>
        <Button variant="outline" size="sm" onClick={onValidate} disabled={chapters.length === 0 || busy.validate}>
          {busy.validate ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Shield className="h-4 w-4 mr-1" />}
          Validate ACX
        </Button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// ACX result banner
// ---------------------------------------------------------------------------

function ACXResultBanner({ result, onDismiss }: { result: ACXValidationResult; onDismiss: () => void }) {
  const { summary } = result;
  const tone = result.passed
    ? "border-green-300 bg-green-50 text-green-900 dark:bg-green-950/30 dark:text-green-200"
    : !result.validated
      ? "border-yellow-300 bg-yellow-50 text-yellow-900 dark:bg-yellow-950/30 dark:text-yellow-200"
      : "border-red-300 bg-red-50 text-red-900 dark:bg-red-950/30 dark:text-red-200";
  const headline = result.passed
    ? `ACX: all ${summary.total} chapter(s) passed.`
    : !result.validated
      ? `ACX: not validated. ${summary.not_validated} of ${summary.total} chapter(s) could not be measured.`
      : `ACX: ${summary.failed} of ${summary.total} chapter(s) failed.`;
  const issues = result.chapters.filter((c) => !c.passed);

  return (
    <div role="status" data-testid="acx-result" className={cn("border-b px-4 py-2 text-sm", tone)}>
      <div className="flex items-center justify-between gap-4">
        <span className="font-medium">{headline}</span>
        <button type="button" className="text-xs underline" onClick={onDismiss}>
          Dismiss
        </button>
      </div>
      {issues.length > 0 && (
        <ul className="mt-1 space-y-0.5 text-xs">
          {issues.map((c) => (
            <li key={c.chapter_id}>
              Chapter {c.chapter_number}: {c.issues.join(" ")}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Chapter list
// ---------------------------------------------------------------------------

function ChapterList({
  chapters,
  selectedId,
  onSelect,
}: {
  chapters: AudiobookChapterSummary[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  return (
    <div className="w-72 border-r flex flex-col bg-card shrink-0">
      <div className="flex items-center justify-between px-4 py-3 border-b">
        <h3 className="text-sm font-semibold text-foreground">Chapters</h3>
        <span className="text-xs text-muted-foreground">{chapters.length} total</span>
      </div>

      <div className="flex-1 overflow-y-auto">
        {chapters.length === 0 ? (
          <div className="p-4 text-center text-sm text-muted-foreground" data-testid="chapters-empty">
            No chapters yet. Chapters are taken from the book&apos;s manuscript when the project is created.
          </div>
        ) : (
          <ul className="py-1">
            {chapters.map((chapter) => {
              const cfg = statusConfig(chapter.status);
              const Icon = cfg.icon;
              const isActive = chapter.id === selectedId;
              return (
                <li
                  key={chapter.id}
                  onClick={() => onSelect(chapter.id)}
                  className={cn(
                    "px-3 py-2.5 cursor-pointer border-l-2 transition-colors hover:bg-accent/50",
                    isActive ? "border-l-primary bg-accent" : "border-l-transparent",
                  )}
                >
                  <div className="flex items-center gap-2">
                    <span className="text-xs text-muted-foreground font-mono shrink-0">{chapter.chapter_number}.</span>
                    <p className="text-sm font-medium text-foreground truncate flex-1">
                      {chapter.chapter_title || `Chapter ${chapter.chapter_number}`}
                    </p>
                    <Icon className={cn("h-4 w-4 shrink-0", cfg.color, cfg.spin && "animate-spin")} />
                  </div>
                  <div className="flex items-center justify-between mt-1 pl-5">
                    <span className="text-xs text-muted-foreground">{cfg.label}</span>
                    <span className="text-xs text-muted-foreground">{formatDuration(chapter.duration_seconds)}</span>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      <div className="border-t px-4 py-2 bg-muted/30">
        <p className="text-xs text-muted-foreground">
          {chapters.filter((c) => c.status === "approved").length} approved |{" "}
          {formatDuration(chapters.reduce((sum, ch) => sum + (ch.duration_seconds || 0), 0))} total
        </p>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Chapter content
// ---------------------------------------------------------------------------

interface ChapterContentProps {
  chapter: AudiobookChapterSummary | null;
  playingSentenceIdx: number;
  onGenerate: (id: string) => void;
  onRegenerate: (id: string) => void;
  onApprove: (id: string, approved: boolean) => void;
}

function ChapterContentPanel({ chapter, playingSentenceIdx, onGenerate, onRegenerate, onApprove }: ChapterContentProps) {
  const sentences = useMemo(() => splitSentences(chapter?.source_text ?? ""), [chapter]);

  if (!chapter) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center text-muted-foreground">
        <BookOpen className="h-12 w-12 mb-4 opacity-30" />
        <p className="text-sm">Select a chapter to view its content and audio.</p>
      </div>
    );
  }

  const inFlight = IN_FLIGHT.includes(chapter.status);

  return (
    <div className="flex-1 flex flex-col overflow-hidden">
      <div className="flex items-center justify-between px-6 py-3 border-b bg-muted/20">
        <div>
          <h2 className="text-base font-semibold">
            Chapter {chapter.chapter_number}: {chapter.chapter_title || `Chapter ${chapter.chapter_number}`}
          </h2>
          <p className="text-xs text-muted-foreground mt-0.5">
            {chapter.word_count} words | {formatDuration(chapter.duration_seconds)}
          </p>
        </div>
        {/* Whole-chapter actions only: per-segment regenerate is not available (501 by design). */}
        <div className="flex items-center gap-2">
          {chapter.status === "pending" && (
            <Button size="sm" onClick={() => onGenerate(chapter.id)}>
              <Mic className="h-4 w-4 mr-1" />
              Generate Audio
            </Button>
          )}
          {chapter.status === "review" && (
            <>
              <Button size="sm" onClick={() => onApprove(chapter.id, true)}>
                <ThumbsUp className="h-4 w-4 mr-1" />
                Approve
              </Button>
              <Button variant="outline" size="sm" onClick={() => onApprove(chapter.id, false)}>
                <MessageSquareWarning className="h-4 w-4 mr-1" />
                Request changes
              </Button>
            </>
          )}
          {(chapter.status === "approved" || chapter.status === "review" || chapter.status === "failed") && (
            <Button variant="outline" size="sm" onClick={() => onRegenerate(chapter.id)}>
              <RefreshCw className="h-4 w-4 mr-1" />
              Regenerate chapter
            </Button>
          )}
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-6">
        {sentences.length === 0 ? (
          <p className="text-sm text-muted-foreground text-center">This chapter has no text.</p>
        ) : (
          <div
            className="max-w-prose mx-auto leading-relaxed"
            style={{ fontFamily: "'Georgia', 'Times New Roman', serif", fontSize: "16px", lineHeight: "1.8" }}
          >
            {sentences.map((sentence, idx) => (
              <span
                key={idx}
                className={cn(
                  "transition-colors",
                  playingSentenceIdx === idx ? "bg-primary/20 text-primary rounded px-0.5" : "text-foreground",
                )}
              >
                {sentence}{" "}
              </span>
            ))}
          </div>
        )}
      </div>

      <div className="h-24 border-t bg-muted/10 flex flex-col">
        <div className="flex items-center justify-between px-4 py-2 border-b">
          <span className="text-xs font-medium text-muted-foreground flex items-center gap-1">
            <FileAudio className="h-3.5 w-3.5" />
            Chapter audio
          </span>
          {inFlight && (
            <span className="text-xs text-blue-500 flex items-center gap-1">
              <Loader2 className="h-3 w-3 animate-spin" />
              Generating audio...
            </span>
          )}
        </div>
        <div className="flex-1 flex items-center justify-center text-sm text-muted-foreground">
          {chapter.audio_url
            ? `Audio ready (${formatDuration(chapter.duration_seconds)})`
            : inFlight
              ? "Audio is being generated..."
              : "No audio yet. Generate audio for this chapter."}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Settings
// ---------------------------------------------------------------------------

interface SettingsPanelProps {
  project: AudiobookProjectDetail;
  voices: Voice[];
  voicesLoading: boolean;
  selectedChapter: AudiobookChapterSummary | null;
  onUpdate: (patch: Record<string, unknown>) => void;
  onAddPronunciation: (word: string, phonetic: string) => void;
}

function SettingsPanel({
  project,
  voices,
  voicesLoading,
  selectedChapter,
  onUpdate,
  onAddPronunciation,
}: SettingsPanelProps) {
  const [word, setWord] = useState("");
  const [phonetic, setPhonetic] = useState("");
  const characterVoices = Object.entries(project.character_voices ?? {});
  const metrics = Object.entries(selectedChapter?.quality_metrics ?? {}).filter(
    ([, v]) => v !== null && v !== undefined,
  );

  return (
    <div className="w-80 border-l flex flex-col bg-card shrink-0">
      <div className="flex items-center gap-2 px-4 py-3 border-b">
        <Settings className="h-4 w-4 text-muted-foreground" />
        <h3 className="text-sm font-semibold text-foreground">Settings</h3>
      </div>

      <div className="flex-1 overflow-y-auto p-4 space-y-6">
        <div className="space-y-2">
          <Label className="text-xs font-medium">Narrator Voice</Label>
          {voicesLoading ? (
            <Skeleton className="h-9 w-full" />
          ) : voices.length === 0 ? (
            <p className="text-xs text-muted-foreground" data-testid="voices-empty">
              No voices are available yet.
            </p>
          ) : (
            <Select
              value={project.narrator_voice_id ?? undefined}
              onValueChange={(v) => onUpdate({ narrator_voice_id: v })}
            >
              <SelectTrigger className="h-9 text-sm" aria-label="Narrator voice">
                <SelectValue placeholder="Select narrator..." />
              </SelectTrigger>
              <SelectContent>
                {voices.map((voice) => (
                  <SelectItem key={voice.id} value={voice.id}>
                    {voice.name} <span className="text-muted-foreground text-xs">({voice.gender})</span>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </div>

        <div className="space-y-2">
          <Label className="text-xs font-medium flex items-center gap-1">
            <Users className="h-3.5 w-3.5" />
            Character Voices
          </Label>
          {characterVoices.length === 0 ? (
            <p className="text-xs text-muted-foreground">No character voices assigned.</p>
          ) : (
            <div className="space-y-2">
              {characterVoices.map(([character, voiceId]) => (
                <Card key={character} className="p-2">
                  <div className="space-y-1.5">
                    <span className="text-xs font-medium">{character}</span>
                    <Select
                      value={voiceId}
                      onValueChange={(v) =>
                        onUpdate({ character_voices: { ...(project.character_voices ?? {}), [character]: v } })
                      }
                    >
                      <SelectTrigger className="h-8 text-xs">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {voices.map((voice) => (
                          <SelectItem key={voice.id} value={voice.id}>
                            {voice.name}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                </Card>
              ))}
            </div>
          )}
        </div>

        <div className="space-y-2">
          <Label className="text-xs font-medium">Measured levels</Label>
          {metrics.length === 0 ? (
            <p className="text-xs text-muted-foreground">
              {selectedChapter ? "Not measured yet: generate this chapter's audio first." : "Select a chapter."}
            </p>
          ) : (
            <dl className="space-y-1">
              {metrics.map(([key, value]) => (
                <div key={key} className="flex items-center justify-between text-xs">
                  <dt className="text-muted-foreground">{QUALITY_LABELS[key] ?? key}</dt>
                  <dd className="font-mono">{Number(value).toFixed(1)} dB</dd>
                </div>
              ))}
            </dl>
          )}
        </div>

        <div className="space-y-2">
          <Label className="text-xs font-medium">Pronunciation Dictionary</Label>
          <input
            type="text"
            aria-label="Word"
            value={word}
            onChange={(e) => setWord(e.target.value)}
            placeholder="Word or name..."
            className="w-full h-8 text-xs rounded-md border border-input bg-background px-2 outline-none focus:ring-1 focus:ring-ring"
          />
          <div className="flex items-center gap-2">
            <input
              type="text"
              aria-label="Pronunciation"
              value={phonetic}
              onChange={(e) => setPhonetic(e.target.value)}
              placeholder="Say it like..."
              className="flex-1 h-8 text-xs rounded-md border border-input bg-background px-2 outline-none focus:ring-1 focus:ring-ring"
            />
            <Button
              variant="outline"
              size="sm"
              className="h-8 px-2"
              aria-label="Add pronunciation"
              disabled={!word.trim() || !phonetic.trim()}
              onClick={() => {
                onAddPronunciation(word.trim(), phonetic.trim());
                setWord("");
                setPhonetic("");
              }}
            >
              <Plus className="h-3.5 w-3.5" />
            </Button>
          </div>
        </div>

        <div className="space-y-3">
          <Label className="text-xs font-medium">Output Settings</Label>
          <div className="space-y-2">
            <Label className="text-xs text-muted-foreground">Format</Label>
            <Select value={project.output_format} onValueChange={(v) => onUpdate({ output_format: v })}>
              <SelectTrigger className="h-8 text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="mp3">MP3</SelectItem>
                <SelectItem value="wav">WAV</SelectItem>
                <SelectItem value="flac">FLAC</SelectItem>
                <SelectItem value="m4b">M4B (Audiobook)</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-2">
            <Label className="text-xs text-muted-foreground">Platform</Label>
            <Select value={project.target_platform} onValueChange={(v) => onUpdate({ target_platform: v })}>
              <SelectTrigger className="h-8 text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {PLATFORMS.map((p) => (
                  <SelectItem key={p.value} value={p.value}>
                    {p.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-2">
            <Label className="text-xs text-muted-foreground">Sample Rate</Label>
            <Select value={String(project.sample_rate)} onValueChange={(v) => onUpdate({ sample_rate: Number(v) })}>
              <SelectTrigger className="h-8 text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {SAMPLE_RATES.map((r) => (
                  <SelectItem key={r} value={String(r)}>
                    {r.toLocaleString()} Hz
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Bottom player (a real <audio> element; disabled when there is no audio)
// ---------------------------------------------------------------------------

interface BottomPlayerProps {
  chapter: AudiobookChapterSummary | null;
  audioRef: React.RefObject<HTMLAudioElement | null>;
  isPlaying: boolean;
  currentTime: number;
  duration: number;
  speed: number;
  volume: number;
  muted: boolean;
  onPlayPause: () => void;
  onSeek: (time: number) => void;
  onSpeedChange: (speed: number) => void;
  onVolumeChange: (volume: number) => void;
  onMuteToggle: () => void;
}

function BottomPlayer({
  chapter,
  isPlaying,
  currentTime,
  duration,
  speed,
  volume,
  muted,
  onPlayPause,
  onSeek,
  onSpeedChange,
  onVolumeChange,
  onMuteToggle,
}: BottomPlayerProps) {
  const hasAudio = !!chapter?.audio_url;

  return (
    <div className="h-16 border-t flex items-center gap-4 px-4 bg-background shrink-0">
      <div className="flex items-center gap-1">
        <Button
          variant="ghost"
          size="icon"
          className="h-8 w-8"
          disabled={!hasAudio}
          onClick={() => onSeek(Math.max(0, currentTime - 10))}
          aria-label="Back 10 seconds"
        >
          <SkipBack className="h-4 w-4" />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          className="h-9 w-9"
          disabled={!hasAudio}
          onClick={onPlayPause}
          aria-label={isPlaying ? "Pause" : "Play"}
        >
          {isPlaying ? <Pause className="h-5 w-5" /> : <Play className="h-5 w-5" />}
        </Button>
        <Button
          variant="ghost"
          size="icon"
          className="h-8 w-8"
          disabled={!hasAudio}
          onClick={() => onSeek(Math.min(duration, currentTime + 10))}
          aria-label="Forward 10 seconds"
        >
          <SkipForward className="h-4 w-4" />
        </Button>
      </div>

      <div className="min-w-0 text-sm">
        {chapter ? (
          <p className="truncate text-foreground">
            Ch. {chapter.chapter_number}: {chapter.chapter_title || `Chapter ${chapter.chapter_number}`}
          </p>
        ) : (
          <p className="text-muted-foreground">No chapter selected</p>
        )}
      </div>

      <div className="flex-1 flex items-center gap-2">
        <span className="text-xs text-muted-foreground font-mono w-12 text-right">{formatDuration(currentTime)}</span>
        <Slider
          value={[currentTime]}
          min={0}
          max={Math.max(duration, 1)}
          step={1}
          onValueChange={([v]) => onSeek(v)}
          disabled={!hasAudio}
          className="flex-1"
        />
        <span className="text-xs text-muted-foreground font-mono w-12">{formatDuration(duration)}</span>
      </div>

      <Select value={speed.toString()} onValueChange={(v) => onSpeedChange(parseFloat(v))}>
        <SelectTrigger className="h-8 w-20 text-xs">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {[0.5, 0.75, 1, 1.25, 1.5, 2].map((s) => (
            <SelectItem key={s} value={s.toString()}>
              {s}x
            </SelectItem>
          ))}
        </SelectContent>
      </Select>

      <div className="flex items-center gap-1">
        <Button variant="ghost" size="icon" className="h-8 w-8" onClick={onMuteToggle} aria-label="Mute">
          {muted ? <VolumeX className="h-4 w-4" /> : <Volume2 className="h-4 w-4" />}
        </Button>
        <Slider
          value={[muted ? 0 : volume]}
          min={0}
          max={100}
          step={1}
          onValueChange={([v]) => onVolumeChange(v)}
          className="w-20"
        />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main component
// ---------------------------------------------------------------------------

interface AudiobookStudioProps {
  projectId: string;
}

export function AudiobookStudio({ projectId }: AudiobookStudioProps) {
  const { data: project, isLoading, error } = useAudiobookProject(projectId);
  const { data: voices = [], isLoading: voicesLoading } = useVoices();
  const { data: cost } = useCostEstimate(projectId);
  // Live progress events refresh the project query (see useAudiobookWebSocket).
  useAudiobookWebSocket(projectId);

  const generateChapter = useGenerateChapter(projectId);
  const regenerateChapter = useRegenerateChapter(projectId);
  const generateAll = useGenerateAllChapters(projectId);
  const pause = usePauseGeneration(projectId);
  const resume = useResumeGeneration(projectId);
  const approve = useApproveChapter(projectId);
  const master = useMasterAudiobook(projectId);
  const validate = useValidateAudiobook(projectId);
  const update = useUpdateAudiobookProject(projectId);
  const addPronunciation = useAddPronunciation();

  const [acxResult, setAcxResult] = useState<ACXValidationResult | null>(null);

  const chapters = useMemo(
    () => [...(project?.chapters ?? [])].sort((a, b) => a.chapter_number - b.chapter_number),
    [project?.chapters],
  );
  const [selectedChapterId, setSelectedChapterId] = useState<string | null>(null);
  useEffect(() => {
    if (!selectedChapterId && chapters.length > 0) setSelectedChapterId(chapters[0].id);
  }, [chapters, selectedChapterId]);
  const selectedChapter = useMemo(
    () => chapters.find((c) => c.id === selectedChapterId) ?? null,
    [chapters, selectedChapterId],
  );

  // Playback
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [audioDuration, setAudioDuration] = useState(0);
  const [playbackSpeed, setPlaybackSpeed] = useState(1);
  const [volume, setVolume] = useState(80);
  const [muted, setMuted] = useState(false);

  useEffect(() => {
    setIsPlaying(false);
    setCurrentTime(0);
    setAudioDuration(selectedChapter?.duration_seconds ?? 0);
  }, [selectedChapterId, selectedChapter?.duration_seconds]);

  useEffect(() => {
    const el = audioRef.current;
    if (!el) return;
    el.playbackRate = playbackSpeed;
    el.volume = volume / 100;
    el.muted = muted;
  }, [playbackSpeed, volume, muted]);

  const handlePlayPause = useCallback(() => {
    const el = audioRef.current;
    if (!el) return;
    if (el.paused) {
      void el.play().catch(() => setIsPlaying(false));
    } else {
      el.pause();
    }
  }, []);

  const handleSeek = useCallback((time: number) => {
    if (audioRef.current) audioRef.current.currentTime = time;
    setCurrentTime(time);
  }, []);

  // Highlight follows playback position proportionally (no per-sentence timings are recorded).
  const playingSentenceIdx = useMemo(() => {
    if (!selectedChapter || !isPlaying || audioDuration <= 0) return -1;
    const count = splitSentences(selectedChapter.source_text ?? "").length;
    if (count === 0) return -1;
    return Math.min(Math.floor((currentTime / audioDuration) * count), count - 1);
  }, [selectedChapter, isPlaying, currentTime, audioDuration]);

  if (isLoading) {
    return (
      <div className="h-full flex" data-testid="studio-loading">
        <Skeleton className="w-72 h-full shrink-0" />
        <div className="flex-1 p-6 space-y-4">
          <Skeleton className="h-8 w-64" />
          <Skeleton className="h-[400px] w-full" />
        </div>
      </div>
    );
  }

  if (error || !project) {
    return (
      <div className="h-full flex flex-col items-center justify-center gap-2 text-center px-4" data-testid="studio-error">
        <AlertCircle className="h-10 w-10 text-destructive" />
        <p className="text-sm text-muted-foreground">This audiobook project could not be loaded.</p>
      </div>
    );
  }

  return (
    <div className="h-full flex flex-col bg-background">
      <TopBar
        project={project}
        cost={cost}
        onRename={(title) => update.mutate({ title })}
        onGenerateAll={() => generateAll.mutate()}
        onPause={() => pause.mutate()}
        onResume={() => resume.mutate()}
        onMaster={() => master.mutate()}
        onValidate={() => validate.mutate(undefined, { onSuccess: (r) => setAcxResult(r) })}
        busy={{
          generateAll: generateAll.isPending,
          pause: pause.isPending,
          resume: resume.isPending,
          master: master.isPending,
          validate: validate.isPending,
        }}
      />

      {acxResult && <ACXResultBanner result={acxResult} onDismiss={() => setAcxResult(null)} />}

      <div className="flex-1 flex overflow-hidden">
        <ChapterList chapters={chapters} selectedId={selectedChapterId} onSelect={setSelectedChapterId} />

        <ChapterContentPanel
          chapter={selectedChapter}
          playingSentenceIdx={playingSentenceIdx}
          onGenerate={(id) => generateChapter.mutate({ chapter_id: id })}
          onRegenerate={(id) => regenerateChapter.mutate({ chapter_id: id })}
          onApprove={(id, approved) => approve.mutate({ chapter_id: id, approved })}
        />

        <SettingsPanel
          project={project}
          voices={voices}
          voicesLoading={voicesLoading}
          selectedChapter={selectedChapter}
          onUpdate={(patch) => update.mutate(patch)}
          onAddPronunciation={(word, phonetic) =>
            addPronunciation.mutate({ word, phonetic, audiobook_project_id: projectId })
          }
        />
      </div>

      {selectedChapter?.audio_url && (
        <audio
          ref={audioRef}
          src={selectedChapter.audio_url}
          preload="metadata"
          onPlay={() => setIsPlaying(true)}
          onPause={() => setIsPlaying(false)}
          onEnded={() => setIsPlaying(false)}
          onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
          onLoadedMetadata={(e) => {
            const d = e.currentTarget.duration;
            if (Number.isFinite(d) && d > 0) setAudioDuration(d);
          }}
          className="hidden"
        />
      )}

      <BottomPlayer
        chapter={selectedChapter}
        audioRef={audioRef}
        isPlaying={isPlaying}
        currentTime={currentTime}
        duration={audioDuration}
        speed={playbackSpeed}
        volume={volume}
        muted={muted}
        onPlayPause={handlePlayPause}
        onSeek={handleSeek}
        onSpeedChange={setPlaybackSpeed}
        onVolumeChange={setVolume}
        onMuteToggle={() => setMuted((prev) => !prev)}
      />
    </div>
  );
}

export default AudiobookStudio;
