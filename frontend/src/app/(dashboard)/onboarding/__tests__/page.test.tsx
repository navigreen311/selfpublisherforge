import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";

const mockGet = jest.fn();
const mockPut = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    put: (...args: unknown[]) => mockPut(...args),
    post: (...args: unknown[]) => mockPost(...args),
  },
}));
const mockPush = jest.fn();
jest.mock("next/navigation", () => ({
  useRouter: () => ({ push: mockPush, replace: jest.fn() }),
  usePathname: () => "/onboarding",
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

import OnboardingPage from "../page";

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <OnboardingPage />
    </QueryClientProvider>
  );
}

function serverState(state: Record<string, unknown>) {
  mockGet.mockImplementation((url: string) => {
    if (url === "/api/v1/preferences/onboarding") return Promise.resolve({ data: state });
    if (url === "/api/v1/projects/p-1") return Promise.resolve({ data: { id: "p-1", title: "Saved Book", status: "draft" } });
    return Promise.reject(new Error(`unexpected GET ${url}`));
  });
}

describe("OnboardingPage (persisted progress)", () => {
  beforeEach(() => {
    [mockGet, mockPut, mockPost, mockPush].forEach((m) => m.mockReset());
    mockPut.mockImplementation((_url: string, body: Record<string, unknown>) =>
      Promise.resolve({ data: { project_id: null, step: null, ...body } })
    );
    window.localStorage.clear();
  });

  it("reads progress from the server, not localStorage", async () => {
    serverState({ status: "not_started", step: null, project_id: null });
    renderPage();
    expect(await screen.findByText("Step 1 of 4")).toBeInTheDocument();
    expect(mockGet).toHaveBeenCalledWith("/api/v1/preferences/onboarding");
  });

  it("resumes where the user left off, with the project already created", async () => {
    serverState({ status: "in_progress", step: "kdp", project_id: "p-1" });
    renderPage();
    expect(await screen.findByText("Step 3 of 4")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Connect KDP" })).toBeInTheDocument();

    // Going back shows the restored project as created, not an empty form.
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(await screen.findByText(/Saved Book/)).toBeInTheDocument();
    await waitFor(() =>
      expect(mockPut).toHaveBeenCalledWith("/api/v1/preferences/onboarding", {
        status: "in_progress",
        step: "project",
        project_id: "p-1",
      })
    );
  });

  it("saves each step as the user advances", async () => {
    serverState({ status: "not_started", step: null, project_id: null });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    await waitFor(() =>
      expect(mockPut).toHaveBeenCalledWith("/api/v1/preferences/onboarding", {
        status: "in_progress",
        step: "project",
        project_id: null,
      })
    );
  });

  it("creates the project through the projects API and records it", async () => {
    serverState({ status: "in_progress", step: "project", project_id: null });
    mockPost.mockResolvedValue({ data: { id: "p-9", title: "Brand New", status: "draft" } });
    renderPage();
    await screen.findByText("Step 2 of 4");
    fireEvent.change(screen.getByLabelText("Project Title"), { target: { value: "Brand New" } });
    // Genre is a Radix select: open it and pick an option.
    const comboboxes = screen.getAllByRole("combobox");
    const genre = comboboxes[comboboxes.length - 1];
    const user = userEvent.setup();
    await user.click(genre);
    await user.click(await screen.findByRole("option", { name: "Fiction" }));
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith("/api/v1/projects/", { title: "Brand New", type: "book", genre: "fiction" })
    );
    await waitFor(() =>
      expect(mockPut).toHaveBeenCalledWith("/api/v1/preferences/onboarding", {
        status: "in_progress",
        step: "project",
        project_id: "p-9",
      })
    );
  });

  it("records skip and completion on the profile", async () => {
    serverState({ status: "in_progress", step: "ai", project_id: null });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Skip setup" }));
    await waitFor(() =>
      expect(mockPut).toHaveBeenCalledWith("/api/v1/preferences/onboarding", { status: "skipped", project_id: null })
    );
    await waitFor(() => expect(mockPush).toHaveBeenCalledWith("/dashboard"));
  });
});
