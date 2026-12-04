import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";

import { BulkActionsToolbar } from "../BulkActionsToolbar";

function setup(overrides: Partial<React.ComponentProps<typeof BulkActionsToolbar>> = {}) {
  const props = {
    selectedCount: 2,
    totalCount: 5,
    onSelectAll: jest.fn(),
    onClearSelection: jest.fn(),
    actions: [
      { key: "tag", label: "Tag", onClick: jest.fn() },
      { key: "delete", label: "Delete", onClick: jest.fn(), variant: "destructive" as const },
    ],
    ...overrides,
  };
  const utils = render(<BulkActionsToolbar {...props} />);
  return { props, ...utils };
}

describe("BulkActionsToolbar", () => {
  it("renders nothing when nothing is selected", () => {
    const { container } = setup({ selectedCount: 0 });
    expect(container).toBeEmptyDOMElement();
  });

  it("shows the selection count and the actions", () => {
    setup();
    expect(screen.getByRole("toolbar", { name: "Bulk actions" })).toBeInTheDocument();
    expect(screen.getByText("2 selected")).toBeInTheDocument();
    expect(screen.getByTestId("bulk-action-tag")).toHaveTextContent("Tag");
    expect(screen.getByTestId("bulk-action-delete")).toHaveTextContent("Delete");
  });

  it("runs an action's handler", async () => {
    const { props } = setup();
    await userEvent.click(screen.getByTestId("bulk-action-tag"));
    expect(props.actions[0].onClick).toHaveBeenCalledTimes(1);
    expect(props.actions[1].onClick).not.toHaveBeenCalled();
  });

  it("selects all when partly selected, clears when all are selected", async () => {
    const { props, rerender } = setup();
    await userEvent.click(screen.getByRole("checkbox", { name: "Select all" }));
    expect(props.onSelectAll).toHaveBeenCalledTimes(1);

    rerender(<BulkActionsToolbar {...props} selectedCount={5} />);
    // Two "Clear selection" controls now: the checkbox and the X button.
    await userEvent.click(screen.getByRole("checkbox", { name: "Clear selection" }));
    expect(props.onClearSelection).toHaveBeenCalledTimes(1);
  });

  it("clears with the X button", async () => {
    const { props } = setup();
    await userEvent.click(screen.getByRole("button", { name: "Clear selection" }));
    expect(props.onClearSelection).toHaveBeenCalledTimes(1);
  });

  it("disables every action while busy", () => {
    setup({ busy: true });
    expect(screen.getByTestId("bulk-action-tag")).toBeDisabled();
    expect(screen.getByTestId("bulk-action-delete")).toBeDisabled();
    expect(screen.getByLabelText("Working")).toBeInTheDocument();
  });

  it("respects a disabled action and renders children", () => {
    setup({
      actions: [{ key: "x", label: "X", onClick: jest.fn(), disabled: true }],
      children: <span>extra control</span>,
    });
    expect(screen.getByTestId("bulk-action-x")).toBeDisabled();
    expect(screen.getByText("extra control")).toBeInTheDocument();
  });
});
