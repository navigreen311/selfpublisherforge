/**
 * P-14: /vote/[token] is the public cover A/B vote page. On main it was a copy
 * of the login form with hard-coded admin credentials and a debug panel that
 * printed part of the access token.
 */
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { NextIntlClientProvider } from "next-intl";
import coverDesignMessages from "@/messages/en/cover-design.json";

const mockGet = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
  },
}));

jest.mock("next/navigation", () => ({
  useParams: () => ({ token: "share-token-abc" }),
  useRouter: () => ({ push: jest.fn(), back: jest.fn() }),
}));

import PublicVotePage from "../page";

const TEST = {
  name: "Which cover?",
  status: "active",
  covers: [
    { id: "c1", title: "Dark", image_url: "https://cdn.example/1.png", thumbnail_url: null },
    { id: "c2", title: "Light", image_url: "https://cdn.example/2.png", thumbnail_url: null },
  ],
};

function renderPage() {
  return render(
    <NextIntlClientProvider locale="en" messages={{ "cover-design": coverDesignMessages }}>
      <PublicVotePage />
    </NextIntlClientProvider>
  );
}

function httpError(status: number) {
  return Object.assign(new Error(`HTTP ${status}`), { response: { status } });
}

beforeEach(() => {
  jest.clearAllMocks();
  window.localStorage.clear();
});

describe("public vote page", () => {
  it("renders the cover variants from the public route, with no login form or credentials", async () => {
    mockGet.mockResolvedValue({ data: { data: TEST } });
    const { container } = renderPage();
    expect(await screen.findByRole("heading", { name: "Which cover?" })).toBeInTheDocument();
    expect(mockGet).toHaveBeenCalledWith("/api/v1/covers/vote/share-token-abc");
    expect(screen.getByAltText("Cover option 1: Dark")).toBeInTheDocument();
    expect(screen.getByAltText("Cover option 2: Light")).toBeInTheDocument();

    expect(container.querySelector('input[type="password"]')).toBeNull();
    expect(container.querySelector('input[type="email"]')).toBeNull();
    expect(container.innerHTML).not.toMatch(/admin/i);
    expect(container.innerHTML).not.toMatch(/token/i);
  });

  it("submits one vote with a per-browser fingerprint and shows the thank-you + results", async () => {
    mockGet.mockResolvedValue({ data: { data: TEST } });
    mockPost.mockResolvedValue({
      data: { data: { success: true, message: "Vote recorded", votes_by_cover: { c1: 3, c2: 1 } } },
    });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Vote for option 2" }));

    expect(await screen.findByText("Thanks for voting!")).toBeInTheDocument();
    const [url, body] = mockPost.mock.calls[0];
    expect(url).toBe("/api/v1/covers/vote/share-token-abc");
    expect(body.cover_id).toBe("c2");
    expect(typeof body.voter_fingerprint).toBe("string");
    expect(body.voter_fingerprint.length).toBeGreaterThan(8);
    expect(screen.queryByRole("button", { name: /Vote for option/ })).not.toBeInTheDocument();
    expect(screen.getByText(/3 votes/)).toBeInTheDocument();
    expect(screen.getByText(/1 vote\b/)).toBeInTheDocument();
  });

  it("does not offer the ballot again to a browser that already voted", async () => {
    window.localStorage.setItem("spf-voted-share-token-abc", "1");
    mockGet.mockResolvedValue({ data: { data: TEST } });
    renderPage();
    expect(await screen.findByText("Thanks for voting!")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Vote for option/ })).not.toBeInTheDocument();
  });

  it("shows a clean message for an unknown link (404)", async () => {
    mockGet.mockRejectedValue(httpError(404));
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent("This vote link is not valid");
  });

  it("shows a generic error for other failures", async () => {
    mockGet.mockRejectedValue(httpError(500));
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong");
  });

  it("shows the closed state for an ended test and when a vote gets 410", async () => {
    mockGet.mockResolvedValue({ data: { data: { ...TEST, status: "ended" } } });
    renderPage();
    expect(await screen.findByText(/This cover test has ended/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Vote for option/ })).not.toBeInTheDocument();
  });

  it("switches to the closed state if the test ends before the vote lands (410)", async () => {
    mockGet.mockResolvedValue({ data: { data: TEST } });
    mockPost.mockRejectedValue(httpError(410));
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Vote for option 1" }));
    await waitFor(() => expect(screen.getByText(/This cover test has ended/)).toBeInTheDocument());
    expect(screen.queryByText("Thanks for voting!")).not.toBeInTheDocument();
  });
});
