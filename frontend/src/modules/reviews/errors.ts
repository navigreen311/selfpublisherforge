/**
 * Human-readable message from a failed review API call.
 *
 * The backend answers with `{ error: { message } }` (AppException envelope,
 * e.g. the 503 "AI text generation is not configured") or `{ detail }`.
 */
export function reviewApiErrorMessage(err: unknown, fallback: string): string {
  if (err && typeof err === "object") {
    const response = (err as { response?: { data?: unknown } }).response;
    const data = response?.data as
      | { error?: { message?: unknown }; detail?: unknown }
      | undefined;
    if (data?.error && typeof data.error.message === "string") return data.error.message;
    if (typeof data?.detail === "string") return data.detail;
  }
  return fallback;
}
