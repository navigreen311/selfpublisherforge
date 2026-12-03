import type { EditorState, EditorObject } from "./components/CoverEditor";
import type { Cover, CoverEditorState } from "./types";

export const DEFAULT_EDITOR_STATE: EditorState = {
  objects: [],
  background: { type: "color", value: "#ffffff" },
  dimensions: { width: 1600, height: 2400 },
};

/** Canvas state -> the backend's EditorState (layers / canvas_dimensions / custom_data). */
export function toSavedState(state: EditorState): CoverEditorState {
  return {
    layers: state.objects as unknown as Record<string, unknown>[],
    canvas_dimensions: state.dimensions,
    custom_data: { background: state.background },
  };
}

/** The saved state on a cover (metadata.editor_state) -> canvas state. */
export function fromSavedState(cover: Cover | undefined): EditorState {
  const saved = cover?.metadata?.editor_state;
  if (!saved) return DEFAULT_EDITOR_STATE;
  const background = saved.custom_data?.background as EditorState["background"] | undefined;
  return {
    objects: (saved.layers ?? []) as unknown as EditorObject[],
    background: background ?? DEFAULT_EDITOR_STATE.background,
    dimensions: saved.canvas_dimensions ?? DEFAULT_EDITOR_STATE.dimensions,
  };
}
