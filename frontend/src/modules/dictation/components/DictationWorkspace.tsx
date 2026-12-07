"use client";

import * as React from "react";
import { Plus, Mic, Loader2, Copy, ListChecks } from "lucide-react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { useTranslations } from "@/hooks/use-translations";
import { extractApiError } from "@/hooks/use-api";
import {
  useDictation,
  useDictationSessions,
  useDictationSession,
  useCreateDictationSession,
  useUpdateDictationSession,
  useRefineSession,
  useRefineText,
  useDictationCommands,
  useCreateDictationCommand,
  useDeleteDictationCommand,
  useDictationSettings,
  useUpdateDictationSettings,
} from "../hooks";
import type { DictationSettings, RefineTextResponse } from "../types";
import { DictationToolbar } from "./DictationToolbar";
import { DictationOverlay } from "./DictationOverlay";
import { RefinementDiff } from "./RefinementDiff";
import { VoiceCommandPanel } from "./VoiceCommandPanel";

// The toolbar offers region codes; the server's default is the bare "en".
function toToolbarLanguage(lang: string | undefined): string {
  if (!lang) return "en-US";
  return lang === "en" ? "en-US" : lang;
}

function RefineNotice({ result }: { result: RefineTextResponse }) {
  const t = useTranslations("dictation");
  return (
    <p
      role="status"
      data-testid="refine-notice"
      className={cn(
        "rounded-md border px-3 py-2 text-xs",
        result.ai_refined
          ? "border-green-200 bg-green-50 text-green-900 dark:bg-green-950/30 dark:text-green-200"
          : "border-yellow-200 bg-yellow-50 text-yellow-900 dark:bg-yellow-950/30 dark:text-yellow-200",
      )}
    >
      {result.ai_refined ? t("refine.aiRefined") : `${t("refine.basicOnly")} ${result.notice ?? ""}`}
    </p>
  );
}

export function DictationWorkspace() {
  const t = useTranslations("dictation");

  const { data: sessionList, isLoading: sessionsLoading, error: sessionsError } = useDictationSessions(1, 50);
  const [sessionId, setSessionId] = React.useState<string | null>(null);
  const { data: session } = useDictationSession(sessionId ?? "");
  const createSession = useCreateDictationSession();
  const updateSession = useUpdateDictationSession();
  const refineSession = useRefineSession();
  const refineText = useRefineText();

  const { data: commands = [] } = useDictationCommands();
  const createCommand = useCreateDictationCommand();
  const deleteCommand = useDeleteDictationCommand();
  const { data: serverSettings } = useDictationSettings();
  const updateSettings = useUpdateDictationSettings();

  const dictation = useDictation(session && session.status !== "ended" ? sessionId : null);
  const { connect, disconnect } = dictation;

  const [localSettings, setLocalSettings] = React.useState<Omit<DictationSettings, "language">>({
    microphoneDeviceId: "",
    autoRefine: false,
    voiceCommandsEnabled: true,
  });
  const settings: DictationSettings = {
    ...localSettings,
    language: toToolbarLanguage(serverSettings?.voice_language),
  };

  const [commandsOpen, setCommandsOpen] = React.useState(false);
  const [refineResult, setRefineResult] = React.useState<RefineTextResponse | null>(null);
  const [reverted, setReverted] = React.useState<Set<number>>(new Set());
  const [acceptedText, setAcceptedText] = React.useState<string | null>(null);
  const [quickText, setQuickText] = React.useState("");

  // Elapsed time while recording (a real clock, not a server metric).
  const [elapsed, setElapsed] = React.useState(0);
  React.useEffect(() => {
    if (!dictation.isRecording || dictation.isPaused) return;
    const id = setInterval(() => setElapsed((s) => s + 1), 1000);
    return () => clearInterval(id);
  }, [dictation.isRecording, dictation.isPaused]);

  // Connect the socket for an open session; drop it when the session changes.
  const sessionStatus = session?.status;
  React.useEffect(() => {
    if (!sessionId || !sessionStatus || sessionStatus === "ended") return;
    connect();
    return () => disconnect();
  }, [sessionId, sessionStatus, connect, disconnect]);

  React.useEffect(() => {
    setRefineResult(null);
    setAcceptedText(null);
    setReverted(new Set());
    setElapsed(0);
  }, [sessionId]);

  const savedTranscript = session?.raw_transcript ?? "";
  const liveTranscript = dictation.fullTranscript;
  const transcript = liveTranscript || savedTranscript;
  const wordCount = transcript ? transcript.split(/\s+/).filter(Boolean).length : 0;

  const handleNewSession = () => {
    createSession.mutate(
      { language: serverSettings?.voice_language ?? "en" },
      {
        onSuccess: (created) => setSessionId(created.id),
        onError: (err) => toast.error(extractApiError(err)),
      },
    );
  };

  const runRefine = React.useCallback(
    (id: string) => {
      refineSession.mutate(
        { id, request: {} },
        {
          onSuccess: (result) => {
            setRefineResult(result);
            setReverted(new Set());
          },
          onError: (err) => toast.error(extractApiError(err)),
        },
      );
    },
    [refineSession],
  );

  const handleStop = () => {
    dictation.stopRecording();
    if (!sessionId) return;
    updateSession.mutate(
      {
        id: sessionId,
        request: { action: "end", raw_transcript: liveTranscript || undefined, duration_seconds: elapsed },
      },
      {
        onSuccess: () => {
          toast.success(t("workspace.saved"));
          if (settings.autoRefine && liveTranscript.trim()) runRefine(sessionId);
        },
        onError: (err) => toast.error(extractApiError(err)),
      },
    );
  };

  const handleRefine = () => {
    if (!sessionId || !savedTranscript.trim()) {
      toast.info(t("workspace.refineNeedsTranscript"));
      return;
    }
    runRefine(sessionId);
  };

  const handleSettingsChange = (patch: Partial<DictationSettings>) => {
    const { language, ...local } = patch;
    if (Object.keys(local).length > 0) setLocalSettings((prev) => ({ ...prev, ...local }));
    if (language) updateSettings.mutate({ voice_language: language });
  };

  const workingText = React.useMemo(() => {
    if (!refineResult) return "";
    if (refineResult.diff.length === 0) return refineResult.refined_text;
    return refineResult.diff
      .map((seg, i) => (reverted.has(i) ? seg.rawText : seg.refinedText))
      .filter(Boolean)
      .join(" ");
  }, [refineResult, reverted]);

  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success(t("workspace.copied"));
    } catch {
      // Clipboard can be blocked; the text stays visible to copy by hand.
    }
  };

  const sessions = sessionList?.sessions ?? [];

  return (
    <div className="container mx-auto py-6 space-y-6" data-testid="dictation-workspace">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <Mic className="h-8 w-8 text-primary" />
          <div>
            <h1 className="text-2xl font-bold">{t("title")}</h1>
            <p className="text-muted-foreground">{t("subtitle")}</p>
          </div>
        </div>
        <div className="flex gap-2">
          <Button variant="outline" onClick={() => setCommandsOpen(true)}>
            <ListChecks className="h-4 w-4 mr-2" />
            {t("workspace.commands")}
          </Button>
          <Button onClick={handleNewSession} disabled={createSession.isPending}>
            <Plus className="h-4 w-4 mr-2" />
            {t("sessions.new")}
          </Button>
        </div>
      </div>

      <div className="grid gap-6 lg:grid-cols-[18rem_1fr]">
        <aside className="rounded-lg border bg-card">
          <h2 className="border-b px-4 py-3 text-sm font-semibold">{t("sessions.heading")}</h2>
          {sessionsLoading ? (
            <p className="p-4 text-sm text-muted-foreground">{t("sessions.loading")}</p>
          ) : sessionsError ? (
            <p className="p-4 text-sm text-destructive">{t("sessions.loadError")}</p>
          ) : sessions.length === 0 ? (
            <p className="p-4 text-sm text-muted-foreground" data-testid="sessions-empty">
              {t("sessions.empty")}
            </p>
          ) : (
            <ul className="py-1">
              {sessions.map((s) => (
                <li key={s.id}>
                  <button
                    type="button"
                    onClick={() => setSessionId(s.id)}
                    className={cn(
                      "w-full px-4 py-2 text-left text-sm hover:bg-accent/50",
                      s.id === sessionId && "bg-accent",
                    )}
                  >
                    <span className="block truncate font-medium">{s.title || t("sessions.untitled")}</span>
                    <span className="flex items-center gap-2 text-xs text-muted-foreground">
                      {t("sessions.words", { count: s.word_count })}
                      <Badge variant="outline" className="text-[10px]">
                        {s.status}
                      </Badge>
                      {s.refinement_applied && <span>{t("sessions.refined")}</span>}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </aside>

        <section className="space-y-4">
          {!sessionId || !session ? (
            <p className="rounded-lg border p-6 text-center text-sm text-muted-foreground">
              {t("workspace.selectPrompt")}
            </p>
          ) : (
            <>
              {session.status === "ended" ? (
                <p className="text-sm text-muted-foreground">{t("workspace.ended")}</p>
              ) : (
                <>
                  {!dictation.connected && (
                    <p className="text-xs text-muted-foreground">{t("workspace.disconnected")}</p>
                  )}
                  {dictation.error && (
                    <p role="alert" className="text-xs text-destructive">
                      {dictation.error}
                    </p>
                  )}
                  <DictationToolbar
                    isRecording={dictation.isRecording}
                    isPaused={dictation.isPaused}
                    duration={elapsed}
                    wpm={dictation.metrics?.wpm ?? 0}
                    audioLevel={0}
                    onStart={() => void dictation.startRecording()}
                    onPause={dictation.pauseRecording}
                    onResume={dictation.resumeRecording}
                    onStop={handleStop}
                    onRefine={handleRefine}
                    settings={settings}
                    onSettingsChange={handleSettingsChange}
                  />
                </>
              )}

              <div className="rounded-lg border p-4 space-y-2">
                <h2 className="text-sm font-semibold">{t("workspace.transcript")}</h2>
                {liveTranscript || dictation.partialText ? (
                  <DictationOverlay
                    partialText={dictation.partialText}
                    finalTexts={dictation.finalTexts}
                    lowConfidenceWords={[]}
                    lastCommand={dictation.voiceCommand ?? undefined}
                    wordCount={wordCount}
                  />
                ) : savedTranscript ? (
                  <p className="whitespace-pre-wrap text-sm" data-testid="saved-transcript">
                    {savedTranscript}
                  </p>
                ) : (
                  <p className="text-sm text-muted-foreground">{t("workspace.noTranscript")}</p>
                )}
                <Button
                  size="sm"
                  variant="outline"
                  onClick={handleRefine}
                  disabled={refineSession.isPending || !savedTranscript.trim()}
                >
                  {refineSession.isPending ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}
                  {refineSession.isPending ? t("workspace.refining") : t("workspace.refine")}
                </Button>
              </div>

              {refineResult && (
                <div className="space-y-2">
                  <RefineNotice result={refineResult} />
                  <RefinementDiff
                    rawText={savedTranscript}
                    refinedText={workingText}
                    diff={refineResult.diff}
                    onAcceptAll={() => {
                      setAcceptedText(workingText);
                      setRefineResult(null);
                    }}
                    onReject={() => setRefineResult(null)}
                    onRevertSentence={(i) =>
                      setReverted((prev) => {
                        const next = new Set(prev);
                        if (next.has(i)) next.delete(i);
                        else next.add(i);
                        return next;
                      })
                    }
                  />
                </div>
              )}

              {acceptedText && (
                <div className="rounded-lg border p-4 space-y-2">
                  <div className="flex items-center justify-between">
                    <h2 className="text-sm font-semibold">{t("workspace.accepted")}</h2>
                    <Button size="sm" variant="ghost" onClick={() => void copy(acceptedText)}>
                      <Copy className="h-4 w-4 mr-1" />
                      {t("workspace.copy")}
                    </Button>
                  </div>
                  <p className="whitespace-pre-wrap text-sm">{acceptedText}</p>
                </div>
              )}
            </>
          )}

          <div className="rounded-lg border p-4 space-y-2">
            <h2 className="text-sm font-semibold">{t("refine.quickHeading")}</h2>
            <textarea
              aria-label={t("refine.quickHeading")}
              value={quickText}
              onChange={(e) => setQuickText(e.target.value)}
              placeholder={t("refine.quickPlaceholder")}
              className="h-24 w-full rounded-md border border-input bg-background p-2 text-sm"
            />
            <Button
              size="sm"
              onClick={() =>
                refineText.mutate(
                  { text: quickText },
                  { onError: (err) => toast.error(extractApiError(err)) },
                )
              }
              disabled={!quickText.trim() || refineText.isPending}
            >
              {t("refine.quickButton")}
            </Button>
            {refineText.data && (
              <div className="space-y-2" data-testid="quick-refine-result">
                <RefineNotice result={refineText.data} />
                <p className="whitespace-pre-wrap text-sm">{refineText.data.refined_text}</p>
              </div>
            )}
          </div>
        </section>
      </div>

      <VoiceCommandPanel
        commands={commands}
        isOpen={commandsOpen}
        onClose={() => setCommandsOpen(false)}
        onAdd={(phrase, action) =>
          createCommand.mutate(
            { trigger_phrase: phrase, action },
            { onError: (err) => toast.error(extractApiError(err)) },
          )
        }
        onDelete={(id) => deleteCommand.mutate(id)}
      />
    </div>
  );
}

export default DictationWorkspace;
