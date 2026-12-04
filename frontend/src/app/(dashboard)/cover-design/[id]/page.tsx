"use client";

import { useState, useCallback, useEffect } from "react";
import { useRouter, useParams } from "next/navigation";
import { ArrowLeft, Save, Download, Loader2 } from "lucide-react";
import { CoverEditor, EditorState, EditorObject } from "@/modules/cover-design/components/CoverEditor";
import { EditorToolbar } from "@/modules/cover-design/components/EditorToolbar";
import { PropertiesPanel } from "@/modules/cover-design/components/PropertiesPanel";
import { LayersPanel } from "@/modules/cover-design/components/LayersPanel";
import { useCover, useSaveCoverEditorState, useExportCover } from "@/modules/cover-design/hooks";
import type { CoverExportFormat } from "@/modules/cover-design/types";
import { DEFAULT_EDITOR_STATE, fromSavedState, toSavedState } from "@/modules/cover-design/editor-state";
import { Skeleton } from "@/components/ui/skeleton";
import { useTranslations } from "@/hooks/use-translations";

const EXPORT_FORMATS: CoverExportFormat[] = ["png", "jpg", "pdf"];

export default function CoverDetailPage() {
  const router = useRouter();
  const params = useParams();
  const coverId = params?.id as string;
  const t = useTranslations("cover-design");

  const { data: cover, isPending, error } = useCover(coverId);
  const saveState = useSaveCoverEditorState(coverId);
  const exportCover = useExportCover(coverId);

  const [selectedObjectId, setSelectedObjectId] = useState<string | null>(null);
  const [editorState, setEditorState] = useState<EditorState>(DEFAULT_EDITOR_STATE);
  const [hydratedFor, setHydratedFor] = useState<string | null>(null);
  const [exportMenuOpen, setExportMenuOpen] = useState(false);

  // Load the saved state once per cover; the canvas reads it on mount (key below).
  useEffect(() => {
    if (cover && hydratedFor !== cover.id) {
      setEditorState(fromSavedState(cover));
      setHydratedFor(cover.id);
    }
  }, [cover, hydratedFor]);

  const handleSave = useCallback(() => {
    saveState.mutate({ editor_state: toSavedState(editorState) });
  }, [editorState, saveState]);

  const handleExport = useCallback(
    (format: CoverExportFormat) => {
      setExportMenuOpen(false);
      exportCover.mutate(
        { format },
        {
          onSuccess: ({ blob, filename }) => {
            const url = URL.createObjectURL(blob);
            const link = document.createElement("a");
            link.href = url;
            link.download = filename;
            link.click();
            URL.revokeObjectURL(url);
          },
        }
      );
    },
    [exportCover]
  );

  const handleAddText = useCallback(() => {
    const newObject: EditorObject = {
      id: `text-${Date.now()}`,
      type: "text",
      x: 100,
      y: 100,
      width: 300,
      height: 50,
      rotation: 0,
      opacity: 1,
      locked: false,
      visible: true,
      zIndex: editorState.objects.length,
      properties: { text: "New Text", fontSize: 32, fontFamily: "Arial", fill: "#000000" },
    };
    setEditorState((prev) => ({ ...prev, objects: [...prev.objects, newObject] }));
    setSelectedObjectId(newObject.id);
  }, [editorState.objects.length]);

  const handleUpdateObject = useCallback((objectId: string, properties: Partial<EditorObject>) => {
    setEditorState((prev) => ({
      ...prev,
      objects: prev.objects.map((obj) => (obj.id === objectId ? { ...obj, ...properties } : obj)),
    }));
  }, []);

  const selectedObject = editorState.objects.find((obj) => obj.id === selectedObjectId) || null;

  if (isPending) {
    return (
      <div className="h-screen flex flex-col">
        <div className="p-4 border-b"><Skeleton className="h-10 w-64" /></div>
        <div className="flex-1 flex items-center justify-center">
          <Loader2 className="h-8 w-8 animate-spin" />
        </div>
      </div>
    );
  }

  if (error || !cover) {
    return (
      <div className="h-screen flex flex-col">
        <div className="flex-1 flex items-center justify-center">
          <p>{t("detail.notFound")}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="h-screen flex flex-col">
      <div className="flex items-center justify-between px-4 py-3 border-b bg-card">
        <div className="flex items-center gap-4">
          <button onClick={() => router.back()} className="p-2 hover:bg-accent rounded-lg" aria-label={t("detail.goBack")}>
            <ArrowLeft className="h-5 w-5" />
          </button>
          <h1 className="text-lg font-semibold">
            {t("editor.title")}: &quot;{cover.title}&quot;
          </h1>
        </div>
        <div className="flex items-center gap-2">
          <span role="status" className="text-xs text-muted-foreground">
            {saveState.isSuccess && t("editor.saved")}
            {saveState.isError && t("editor.saveFailed")}
            {exportCover.isError && t("editor.exportFailed")}
          </span>
          <button
            onClick={handleSave}
            disabled={saveState.isPending}
            className="flex items-center gap-2 px-4 py-2 text-sm bg-primary text-primary-foreground rounded-lg disabled:opacity-50"
          >
            {saveState.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
            {saveState.isPending ? t("editor.saving") : t("editor.save")}
          </button>
          <div className="relative">
            <button
              onClick={() => setExportMenuOpen(!exportMenuOpen)}
              disabled={exportCover.isPending}
              aria-haspopup="menu"
              aria-expanded={exportMenuOpen}
              className="flex items-center gap-2 px-4 py-2 text-sm border rounded-lg disabled:opacity-50"
            >
              {exportCover.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Download className="h-4 w-4" />}
              {t("editor.export")}
            </button>
            {exportMenuOpen && (
              <div role="menu" className="absolute right-0 mt-1 w-32 rounded-lg border bg-card shadow-md z-10">
                {EXPORT_FORMATS.map((format) => (
                  <button
                    key={format}
                    role="menuitem"
                    onClick={() => handleExport(format)}
                    className="block w-full px-3 py-2 text-left text-sm hover:bg-accent"
                  >
                    {format.toUpperCase()}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      <div className="px-4 py-2 border-b">
        <EditorToolbar onAddText={handleAddText} hasSelection={selectedObjectId !== null} />
      </div>

      <div className="flex-1 flex overflow-hidden">
        <div className="flex-1 overflow-auto">
          <CoverEditor
            key={hydratedFor ?? "initial"}
            initialState={editorState}
            selectedObjectId={selectedObjectId}
            onSelectionChange={setSelectedObjectId}
            onStateChange={setEditorState}
            className="h-full"
          />
        </div>
        <PropertiesPanel selectedObject={selectedObject} onUpdate={handleUpdateObject} />
      </div>

      <LayersPanel
        objects={editorState.objects}
        selectedObjectId={selectedObjectId}
        onSelect={setSelectedObjectId}
        onUpdate={handleUpdateObject}
      />
    </div>
  );
}
