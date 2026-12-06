import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import messages from "@/messages/en/privacy.json";

// ─── Mocks ──────────────────────────────────────────────────────────────────

const mockGet = jest.fn();
const mockPost = jest.fn();

jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
  },
}));

// Resolve keys against the real en/privacy.json, so a missing key shows up as
// the raw key path in the assertions below.
jest.mock("@/hooks/use-translations", () => ({
  useTranslations: () => (key: string, values?: Record<string, unknown>) => {
    const msgs = require("@/messages/en/privacy.json");
    const found = key
      .split(".")
      .reduce<unknown>(
        (node, part) =>
          node && typeof node === "object"
            ? (node as Record<string, unknown>)[part]
            : undefined,
        msgs
      );
    if (typeof found !== "string") return key;
    return found.replace(/\{(\w+)\}/g, (_m, name: string) =>
      String(values?.[name] ?? "")
    );
  },
}));

import PrivacySettingsPage from "../page";

// ─── Fixtures ───────────────────────────────────────────────────────────────

function listResponse(items: unknown[] = []) {
  return {
    data: { items, export_ttl_hours: 48, erasure_grace_days: 7 },
  };
}

const READY_EXPORT = {
  id: "11111111-2222-3333-4444-555555555555",
  kind: "export",
  status: "ready",
  created_at: "2026-12-03T10:00:00Z",
  scheduled_for: null,
  completed_at: "2026-12-03T10:01:00Z",
  cancelled_at: null,
  expires_at: "2026-12-05T10:01:00Z",
  file_size: 1234,
  error: null,
};

const SCHEDULED_ERASURE = {
  id: "99999999-8888-7777-6666-555555555555",
  kind: "erasure",
  status: "scheduled",
  created_at: "2026-12-03T10:00:00Z",
  scheduled_for: "2026-12-10T10:00:00Z",
  completed_at: null,
  cancelled_at: null,
  expires_at: null,
  file_size: null,
  error: null,
};

function apiError(status: number, code: string) {
  return Object.assign(new Error(code), {
    response: { status, data: { error: { code, message: code } } },
  });
}

beforeEach(() => {
  mockGet.mockReset();
  mockPost.mockReset();
});

// ─── Tests ──────────────────────────────────────────────────────────────────

describe("Privacy settings page", () => {
  it("renders the export and erasure sections with real copy", async () => {
    mockGet.mockResolvedValueOnce(listResponse());
    render(<PrivacySettingsPage />);

    expect(await screen.findByText(messages.export.title)).toBeInTheDocument();
    expect(screen.getByText(messages.erasure.title)).toBeInTheDocument();
    expect(screen.getByText(messages.export.none)).toBeInTheDocument();
    expect(screen.getByText(/for 48 hours/)).toBeInTheDocument();
    expect(screen.getByText(/runs 7 days after/)).toBeInTheDocument();
    expect(mockGet).toHaveBeenCalledWith("/api/v1/privacy/requests");
  });

  it("requests an export and reloads the list", async () => {
    mockGet
      .mockResolvedValueOnce(listResponse())
      .mockResolvedValueOnce(
        listResponse([{ ...READY_EXPORT, status: "pending", expires_at: null }])
      );
    mockPost.mockResolvedValueOnce({ data: {} });
    render(<PrivacySettingsPage />);

    await userEvent.click(
      await screen.findByRole("button", { name: messages.export.request })
    );

    expect(mockPost).toHaveBeenCalledWith("/api/v1/privacy/exports");
    expect(await screen.findByText(messages.export.requested)).toBeInTheDocument();
    expect(screen.getByText(messages.history.status.pending)).toBeInTheDocument();
    // While one is being prepared, another cannot be requested.
    expect(
      screen.getByRole("button", { name: messages.export.request })
    ).toBeDisabled();
  });

  it("downloads a ready export as a blob", async () => {
    mockGet
      .mockResolvedValueOnce(listResponse([READY_EXPORT]))
      .mockResolvedValueOnce({ data: new Blob(["zip"]) });
    const createUrl = jest.fn(() => "blob:x");
    const revokeUrl = jest.fn();
    Object.assign(URL, { createObjectURL: createUrl, revokeObjectURL: revokeUrl });
    const click = jest
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => {});

    render(<PrivacySettingsPage />);
    await userEvent.click(
      await screen.findByRole("button", { name: messages.export.download })
    );

    await waitFor(() =>
      expect(mockGet).toHaveBeenCalledWith(
        `/api/v1/privacy/exports/${READY_EXPORT.id}/download`,
        { responseType: "blob" }
      )
    );
    expect(click).toHaveBeenCalled();
    expect(revokeUrl).toHaveBeenCalledWith("blob:x");
    click.mockRestore();
  });

  it("explains an expired export", async () => {
    mockGet
      .mockResolvedValueOnce(listResponse([READY_EXPORT]))
      .mockRejectedValueOnce(apiError(410, "EXPORT_EXPIRED"))
      .mockResolvedValueOnce(
        listResponse([{ ...READY_EXPORT, status: "expired" }])
      );
    render(<PrivacySettingsPage />);
    await userEvent.click(
      await screen.findByRole("button", { name: messages.export.download })
    );
    expect(await screen.findByText(messages.errors.expired)).toBeInTheDocument();
  });

  it("requires the password and the confirmation before erasure", async () => {
    mockGet
      .mockResolvedValueOnce(listResponse())
      .mockResolvedValueOnce(listResponse([SCHEDULED_ERASURE]));
    mockPost.mockResolvedValueOnce({ data: SCHEDULED_ERASURE });
    render(<PrivacySettingsPage />);

    const submit = await screen.findByRole("button", {
      name: messages.erasure.request,
    });
    expect(submit).toBeDisabled();

    await userEvent.type(screen.getByLabelText(messages.erasure.password), "pw");
    expect(submit).toBeDisabled();
    await userEvent.click(screen.getByLabelText(messages.erasure.confirmLabel));
    expect(submit).toBeEnabled();

    await userEvent.click(submit);
    expect(mockPost).toHaveBeenCalledWith("/api/v1/privacy/erasure", {
      password: "pw",
      confirm: true,
    });
    expect(
      await screen.findByRole("button", { name: messages.erasure.cancel })
    ).toBeInTheDocument();
  });

  it("shows the wrong-password and last-owner refusals", async () => {
    mockGet.mockResolvedValue(listResponse());
    mockPost
      .mockRejectedValueOnce(apiError(403, "REAUTH_FAILED"))
      .mockRejectedValueOnce(apiError(409, "LAST_OWNER"));
    render(<PrivacySettingsPage />);

    await userEvent.type(
      await screen.findByLabelText(messages.erasure.password),
      "bad"
    );
    await userEvent.click(screen.getByLabelText(messages.erasure.confirmLabel));
    const submit = screen.getByRole("button", { name: messages.erasure.request });

    await userEvent.click(submit);
    expect(await screen.findByText(messages.errors.wrongPassword)).toBeInTheDocument();

    await userEvent.click(submit);
    expect(await screen.findByText(messages.errors.lastOwner)).toBeInTheDocument();
  });

  it("cancels a scheduled erasure", async () => {
    mockGet
      .mockResolvedValueOnce(listResponse([SCHEDULED_ERASURE]))
      .mockResolvedValueOnce(
        listResponse([{ ...SCHEDULED_ERASURE, status: "cancelled" }])
      );
    mockPost.mockResolvedValueOnce({ data: {} });
    render(<PrivacySettingsPage />);

    await userEvent.click(
      await screen.findByRole("button", { name: messages.erasure.cancel })
    );
    expect(mockPost).toHaveBeenCalledWith(
      `/api/v1/privacy/erasure/${SCHEDULED_ERASURE.id}/cancel`
    );
    expect(await screen.findByText(messages.erasure.cancelled)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: messages.erasure.request })
    ).toBeInTheDocument();
  });

  it("says so when the requests cannot be loaded", async () => {
    mockGet.mockRejectedValueOnce(new Error("network"));
    render(<PrivacySettingsPage />);
    expect(await screen.findByText(messages.loadError)).toBeInTheDocument();
  });
});
