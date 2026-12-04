import React from "react";
import { render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";

jest.mock("next/navigation", () => ({
  useRouter: () => ({ push: jest.fn(), replace: jest.fn(), back: jest.fn() }),
  usePathname: () => "/projects",
  useSearchParams: () => new URLSearchParams(),
}));

jest.mock("next/link", () => {
  return ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>
      {children}
    </a>
  );
});

const mockUseProjects = jest.fn();
jest.mock("@/modules/projects/hooks", () => ({
  useProjects: (...args: unknown[]) => mockUseProjects(...args),
  useDeleteProject: () => ({ mutateAsync: jest.fn(), isPending: false }),
  useUpdateProject: () => ({ mutateAsync: jest.fn(), isPending: false }),
}));

const statusMutate = jest.fn();
const tagsMutate = jest.fn();
const deleteMutate = jest.fn();
const exportMutate = jest.fn();
jest.mock("@/modules/projects/bulk", () => ({
  useBulkStatus: () => ({ mutateAsync: statusMutate, isPending: false }),
  useBulkTags: () => ({ mutateAsync: tagsMutate, isPending: false }),
  useBulkDelete: () => ({ mutateAsync: deleteMutate, isPending: false }),
  useBulkExport: () => ({ mutateAsync: exportMutate, isPending: false }),
}));

import ProjectsPage from "../page";

const projects = [
  {
    id: "p1",
    title: "Alpha",
    type: "book" as const,
    status: "draft" as const,
    settings: null,
    pen_name_id: null,
    books: [],
    tags: ["launch"],
    created_at: "2025-01-01T00:00:00Z",
    updated_at: "2025-03-01T00:00:00Z",
  },
  {
    id: "p2",
    title: "Beta",
    type: "book" as const,
    status: "active" as const,
    settings: null,
    pen_name_id: null,
    books: [],
    tags: [],
    created_at: "2025-01-02T00:00:00Z",
    updated_at: "2025-02-01T00:00:00Z",
  },
];

async function selectBoth() {
  await userEvent.click(screen.getByRole("checkbox", { name: "Select project Alpha" }));
  await userEvent.click(screen.getByRole("checkbox", { name: "Select project Beta" }));
}

describe("ProjectsPage bulk operations", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockUseProjects.mockReturnValue({ data: projects, isLoading: false, isError: false, error: null });
  });

  it("shows the toolbar only once something is selected, and tags on cards", async () => {
    render(<ProjectsPage />);
    expect(screen.queryByRole("toolbar", { name: "Bulk actions" })).not.toBeInTheDocument();
    expect(screen.getByText("launch")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("checkbox", { name: "Select project Alpha" }));
    expect(screen.getByRole("toolbar", { name: "Bulk actions" })).toBeInTheDocument();
    expect(screen.getByText("1 selected")).toBeInTheDocument();
  });

  it("changes status for the selection and reports per-item failures", async () => {
    statusMutate.mockResolvedValue({
      action: "status",
      requested: 2,
      succeeded: 1,
      failed: 1,
      results: [
        { project_id: "p1", ok: true, code: "updated", message: null },
        { project_id: "p2", ok: false, code: "not_found", message: "Project not found" },
      ],
    });
    render(<ProjectsPage />);
    await selectBoth();

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Set status" }), "archived");

    expect(statusMutate).toHaveBeenCalledWith({ project_ids: ["p1", "p2"], status: "archived" });
    const notice = await screen.findByTestId("bulk-notice");
    expect(within(notice).getByText("1 of 2 done")).toBeInTheDocument();
    expect(within(notice).getByText("1 could not be changed:")).toBeInTheDocument();
    expect(within(notice).getByText(/Beta:\s*not found or no longer available/)).toBeInTheDocument();
    // The failed item stays selected for a retry.
    expect(screen.getByText("1 selected")).toBeInTheDocument();
  });

  it("tags the selection from the dialog", async () => {
    tagsMutate.mockResolvedValue({ action: "tag", requested: 2, succeeded: 2, failed: 0, results: [] });
    render(<ProjectsPage />);
    await selectBoth();

    await userEvent.click(screen.getByTestId("bulk-action-tag"));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Apply" }));
    expect(within(dialog).getByText("Enter at least one tag to add or remove.")).toBeInTheDocument();
    expect(tagsMutate).not.toHaveBeenCalled();

    await userEvent.type(within(dialog).getByLabelText("Add tags"), "spring launch, romance");
    await userEvent.type(within(dialog).getByLabelText("Remove tags"), "old");
    await userEvent.click(within(dialog).getByRole("button", { name: "Apply" }));

    expect(tagsMutate).toHaveBeenCalledWith({
      project_ids: ["p1", "p2"],
      add: ["spring launch", "romance"],
      remove: ["old"],
    });
    expect(await screen.findByText("2 of 2 done")).toBeInTheDocument();
  });

  it("deletes the selection only after confirmation", async () => {
    deleteMutate.mockResolvedValue({ action: "delete", requested: 2, succeeded: 2, failed: 0, results: [] });
    render(<ProjectsPage />);
    await selectBoth();

    await userEvent.click(screen.getByTestId("bulk-action-delete"));
    expect(deleteMutate).not.toHaveBeenCalled();
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Delete 2 projects?")).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));

    await waitFor(() => expect(deleteMutate).toHaveBeenCalledWith({ project_ids: ["p1", "p2"] }));
  });

  it("exports the selection and says what was downloaded", async () => {
    exportMutate.mockResolvedValue({ filename: "projects-20261203.csv", exported: 2, failed: 0 });
    render(<ProjectsPage />);
    await selectBoth();

    await userEvent.click(screen.getByTestId("bulk-action-export-csv"));
    expect(exportMutate).toHaveBeenCalledWith({ project_ids: ["p1", "p2"], format: "csv" });
    expect(
      await screen.findByText("Downloaded projects-20261203.csv: 2 exported, 0 skipped"),
    ).toBeInTheDocument();
  });

  it("shows a request error", async () => {
    exportMutate.mockRejectedValue(new Error("Network down"));
    render(<ProjectsPage />);
    await userEvent.click(screen.getByRole("checkbox", { name: "Select project Alpha" }));
    await userEvent.click(screen.getByTestId("bulk-action-export-json"));
    expect(await screen.findByText("The bulk action failed: Network down")).toBeInTheDocument();
  });
});
