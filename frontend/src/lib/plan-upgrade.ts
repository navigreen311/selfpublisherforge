import { toast } from "sonner";

/**
 * Global handling of the backend's plan gate (core/tier_guard.enforce, P-19).
 *
 * A request to a module the organisation's plan does not include answers
 *   402 { "error": { "code": "PLAN_UPGRADE_REQUIRED", "message": "...",
 *                    "details": [{ "module", "required_tier", "current_tier", "upgrade_path" }] } }
 * Without this, each page showed its own generic failure (or nothing). The
 * axios interceptor in lib/api.ts calls notifyPlanUpgrade for every 402, so
 * the user sees one prompt that names the plan and links to the upgrade page.
 */

export const PLAN_UPGRADE_TOAST_ID = "plan-upgrade-required";
export const DEFAULT_UPGRADE_PATH = "/settings/billing";

export interface PlanUpgradeInfo {
  message: string;
  module: string | null;
  requiredTier: string | null;
  currentTier: string | null;
  upgradePath: string;
}

function isSafeInternalPath(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.startsWith("/") &&
    !value.startsWith("//") &&
    !value.includes("\\") &&
    value.length <= 200
  );
}

/** Reads the 402 envelope; null when the error is not a plan-gate refusal. */
export function planUpgradeInfo(error: unknown): PlanUpgradeInfo | null {
  const response = (error as { response?: { status?: number; data?: unknown } } | null)?.response;
  if (!response || response.status !== 402) return null;
  const body = (response.data ?? {}) as {
    error?: { code?: string; message?: string; details?: Array<Record<string, unknown>> };
  };
  const envelope = body.error;
  if (envelope?.code && envelope.code !== "PLAN_UPGRADE_REQUIRED") return null;
  const detail = Array.isArray(envelope?.details) ? envelope?.details[0] ?? {} : {};
  const str = (v: unknown) => (typeof v === "string" && v ? v : null);
  return {
    message:
      str(envelope?.message) ?? "This feature is not included in your plan. Upgrade to use it.",
    module: str(detail.module),
    requiredTier: str(detail.required_tier),
    currentTier: str(detail.current_tier),
    upgradePath: isSafeInternalPath(detail.upgrade_path) ? detail.upgrade_path : DEFAULT_UPGRADE_PATH,
  };
}

/**
 * Shows the upgrade prompt for a 402 (one toast at a time, however many
 * requests were refused together). Returns true when it handled the error.
 */
export function notifyPlanUpgrade(error: unknown): boolean {
  const info = planUpgradeInfo(error);
  if (!info) return false;
  toast.error(info.message, {
    id: PLAN_UPGRADE_TOAST_ID,
    duration: 10_000,
    action: {
      label: "Upgrade plan",
      onClick: () => {
        if (typeof window !== "undefined") window.location.assign(info.upgradePath);
      },
    },
  });
  return true;
}
