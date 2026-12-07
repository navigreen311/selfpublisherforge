import React from "react";
import { render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";

const mockUsePenNames = jest.fn();
const mockUseAnalytics = jest.fn();
const createMutate = jest.fn();
const updateMutate = jest.fn();
const defaultMutate = jest.fn();
const deleteMutate = jest.fn();

jest.mock("@/modules/pen-names/hooks", () => {
  const actual = jest.requireActual("@/modules/pen-names/hooks");
  return {
    penNameInUseProjects: actual.penNameInUseProjects,
    usePenNames: () => mockUsePenNames(),
    usePenNameAnalytics: () => mockUseAnalytics(),
    useCreatePenName: () => ({ mutateAsync: createMutate, isPending: false }),
    useUpdatePenName: () => ({ mutateAsync: updateMutate, isPending: false }),
    useSetDefaultPenName: () => ({ mutate: defaultMutate, isPending: false }),
    useDeletePenName: () => ({ mutateAsync: deleteMutate, isPending: false }),
  };
});

import PenNamesPage from "../page";

const jane = {
  id: "pn-1",
  name: "Jane Quill",
  bio: "Writes cosy mysteries.",
  photo_url: "https://cdn.example.com/jane.jpg",
  website: "https://janequill.example.com",
  is_default: true,
  active: true,
  project_count: 2,
  created_at: "2025-01-01T00:00:00Z",
  updated_at: "2025-01-01T00:00:00Z",
};
const max = {
  ...jane,
  id: "pn-2",
  name: "Max Steel",
  bio: null,
  photo_url: null,
  website: null,
  is_default: false,
  project_count: 0,
};

const analytics = {
  revenue_basis: "Sum of royalty_records.net_revenue for linked books",
  items: [
    {
      pen_name_id: "pn-1",
      name: "Jane Quill",
      project_count: 2,
      book_count: 3,
      revenue: [{ currency: "USD", net_revenue: "14.75", record_count: 2 }],
      revenue_basis: "x",
    },
    { pen_name_id: "pn-2", name: "Max Steel", project_count: 0, book_count: 0, revenue: [], revenue_basis: "x" },
  ],
};

function loaded(list = [jane, max]) {
  mockUsePenNames.mockReturnValue({
    data: { pen_names: list, total: list.length, default_pen_name_id: "pn-1" },
    isLoading: false,
    isError: false,
    error: null,
  });
  mockUseAnalytics.mockReturnValue({ data: analytics });
}

describe("PenNamesPage", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("shows loading, then an empty state", () => {
    mockUsePenNames.mockReturnValue({ data: undefined, isLoading: true, isError: false, error: null });
    mockUseAnalytics.mockReturnValue({ data: undefined });
    const { rerender } = render(<PenNamesPage />);
    expect(screen.getByTestId("pen-names-loading")).toBeInTheDocument();

    loaded([]);
    rerender(<PenNamesPage />);
    expect(screen.getByText("No pen names yet")).toBeInTheDocument();
  });

  it("shows an error", () => {
    mockUsePenNames.mockReturnValue({ data: undefined, isLoading: false, isError: true, error: { message: "boom" } });
    mockUseAnalytics.mockReturnValue({ data: undefined });
    render(<PenNamesPage />);
    expect(screen.getByText("Failed to load pen names")).toBeInTheDocument();
    expect(screen.getByText("boom")).toBeInTheDocument();
  });

  it("lists pen names with their profile, analytics and the revenue basis", () => {
    loaded();
    render(<PenNamesPage />);
    const card = screen.getByTestId("pen-name-pn-1");
    expect(within(card).getByText("Jane Quill")).toBeInTheDocument();
    expect(within(card).getByText("Default")).toBeInTheDocument();
    expect(within(card).getByRole("img", { name: "Photo of Jane Quill" })).toHaveAttribute(
      "src",
      "https://cdn.example.com/jane.jpg",
    );
    const link = within(card).getByRole("link", { name: /janequill\.example\.com/ });
    expect(link).toHaveAttribute("rel", "noopener noreferrer nofollow");
    expect(within(card).getByText("3")).toBeInTheDocument(); // books
    expect(within(card).getByText("14.75 USD")).toBeInTheDocument();
    expect(within(screen.getByTestId("pen-name-pn-2")).getByText("None recorded")).toBeInTheDocument();
    expect(screen.getByTestId("revenue-basis")).toHaveTextContent("royalty_records.net_revenue");
  });

  it("creates a pen name", async () => {
    loaded();
    createMutate.mockResolvedValue({});
    render(<PenNamesPage />);
    await userEvent.click(screen.getByRole("button", { name: /New pen name/ }));
    const dialog = await screen.findByRole("dialog");

    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(within(dialog).getByText("Name is required.")).toBeInTheDocument();

    await userEvent.type(within(dialog).getByLabelText("Name"), "Ada Ink");
    await userEvent.type(within(dialog).getByLabelText("Website"), "https://ada.example.com");
    await userEvent.click(within(dialog).getByRole("checkbox", { name: "Use as the default for new projects" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(createMutate).toHaveBeenCalledWith({
      name: "Ada Ink",
      bio: null,
      photo_url: "",
      website: "https://ada.example.com",
      is_default: true,
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("shows the server's validation message", async () => {
    loaded();
    updateMutate.mockRejectedValue({ response: { data: { detail: [{ msg: "must be an absolute http(s) URL" }] } } });
    render(<PenNamesPage />);
    await userEvent.click(screen.getByRole("button", { name: "Edit Jane Quill" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByLabelText("Name")).toHaveValue("Jane Quill");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(updateMutate).toHaveBeenCalledWith(expect.objectContaining({ id: "pn-1" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("must be an absolute http(s) URL");
  });

  it("toggles the default", async () => {
    loaded();
    render(<PenNamesPage />);
    await userEvent.click(within(screen.getByTestId("pen-name-pn-2")).getByRole("button", { name: /Make default/ }));
    expect(defaultMutate).toHaveBeenCalledWith("pn-2");
    await userEvent.click(within(screen.getByTestId("pen-name-pn-1")).getByRole("button", { name: /Remove default/ }));
    expect(defaultMutate).toHaveBeenCalledWith(null);
  });

  it("deletes an unused pen name", async () => {
    loaded();
    deleteMutate.mockResolvedValue({});
    render(<PenNamesPage />);
    await userEvent.click(screen.getByRole("button", { name: "Delete Max Steel" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(deleteMutate).toHaveBeenCalledWith({ id: "pn-2", reassignTo: undefined, unassign: false });
  });

  it("on 409 lists the projects and requires an explicit reassign or unassign", async () => {
    loaded();
    deleteMutate.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          error: {
            code: "PEN_NAME_IN_USE",
            message: "in use",
            details: [
              { project_id: "p1", title: "Alpha" },
              { project_id: "p2", title: "Beta" },
            ],
          },
        },
      },
    });
    deleteMutate.mockResolvedValueOnce({});
    render(<PenNamesPage />);
    await userEvent.click(screen.getByRole("button", { name: "Delete Jane Quill" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));

    const list = await within(dialog).findByTestId("blocking-projects");
    expect(within(list).getByText("Alpha")).toBeInTheDocument();
    expect(within(list).getByText("Beta")).toBeInTheDocument();
    const move = within(dialog).getByRole("button", { name: "Move and delete" });
    expect(move).toBeDisabled();

    await userEvent.selectOptions(within(dialog).getByLabelText("Move projects to"), "pn-2");
    await userEvent.click(move);
    expect(deleteMutate).toHaveBeenLastCalledWith({ id: "pn-1", reassignTo: "pn-2", unassign: false });
  });

  it("can clear the projects instead of moving them", async () => {
    loaded();
    deleteMutate.mockRejectedValueOnce({
      response: { status: 409, data: { error: { code: "PEN_NAME_IN_USE", details: [{ project_id: "p1", title: "Alpha" }] } } },
    });
    deleteMutate.mockResolvedValueOnce({});
    render(<PenNamesPage />);
    await userEvent.click(screen.getByRole("button", { name: "Delete Jane Quill" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await userEvent.click(await within(dialog).findByRole("button", { name: "Clear and delete" }));
    expect(deleteMutate).toHaveBeenLastCalledWith({ id: "pn-1", reassignTo: undefined, unassign: true });
  });
});
