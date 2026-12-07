const mockToastError = jest.fn();
jest.mock("sonner", () => ({ toast: { error: (...a: unknown[]) => mockToastError(...a) } }));
jest.mock("@/lib/store", () => ({
  useAuthStore: { getState: () => ({ refreshToken: null, logout: jest.fn(), setTokens: jest.fn() }) },
}));

import { api } from "@/lib/api";
import { notifyPlanUpgrade, planUpgradeInfo, PLAN_UPGRADE_TOAST_ID } from "@/lib/plan-upgrade";

function planError(details: Record<string, unknown> = {}, status = 402, code = "PLAN_UPGRADE_REQUIRED") {
  return {
    config: {},
    response: {
      status,
      data: {
        error: {
          code,
          message: "The audiobook module needs the Pro plan or higher; your organization is on Free.",
          details: [
            { module: "audiobook", required_tier: "pro", current_tier: "free", upgrade_path: "/settings/billing", ...details },
          ],
        },
      },
    },
  };
}

type Rejected = (e: unknown) => Promise<unknown>;
function responseRejected(): Rejected {
  const handlers = (api.interceptors.response as unknown as { handlers: Array<{ rejected: Rejected }> }).handlers;
  return handlers[handlers.length - 1].rejected;
}

describe("global 402 plan upgrade prompt (P-24B)", () => {
  beforeEach(() => mockToastError.mockReset());

  it("reads the tier guard's envelope", () => {
    expect(planUpgradeInfo(planError())).toEqual({
      message: "The audiobook module needs the Pro plan or higher; your organization is on Free.",
      module: "audiobook",
      requiredTier: "pro",
      currentTier: "free",
      upgradePath: "/settings/billing",
    });
  });

  it("the api client shows one upgrade toast for a 402 and still rejects", async () => {
    const err = planError();
    await expect(responseRejected()(err)).rejects.toBe(err);
    expect(mockToastError).toHaveBeenCalledTimes(1);
    const [message, opts] = mockToastError.mock.calls[0];
    expect(message).toMatch(/Pro plan/);
    expect(opts.id).toBe(PLAN_UPGRADE_TOAST_ID);
    expect(opts.action.label).toBe("Upgrade plan");
  });

  it("does not prompt for other errors", async () => {
    const err = { config: { _retry: true }, response: { status: 403, data: {} } };
    await expect(responseRejected()(err)).rejects.toBe(err);
    expect(mockToastError).not.toHaveBeenCalled();
    expect(notifyPlanUpgrade(planError({}, 402, "SOMETHING_ELSE"))).toBe(false);
  });

  it("never links off-site, whatever the server sends", () => {
    expect(planUpgradeInfo(planError({ upgrade_path: "//evil.example" }))?.upgradePath).toBe("/settings/billing");
    expect(planUpgradeInfo(planError({ upgrade_path: "https://evil.example" }))?.upgradePath).toBe(
      "/settings/billing"
    );
  });

  it("the toast action navigates to the upgrade page", () => {
    const assign = jest.fn();
    const original = window.location;
    Object.defineProperty(window, "location", { configurable: true, value: { ...original, assign } });
    try {
      notifyPlanUpgrade(planError());
      mockToastError.mock.calls[0][1].action.onClick();
      expect(assign).toHaveBeenCalledWith("/settings/billing");
    } finally {
      Object.defineProperty(window, "location", { configurable: true, value: original });
    }
  });
});
