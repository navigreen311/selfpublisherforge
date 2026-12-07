import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";

const mockPush = jest.fn();
// A stable router, like Next's: a new object per render re-runs the
// palette's search effect forever.
const mockRouter = { push: (href: string) => mockPush(href) };
jest.mock("next/navigation", () => ({ useRouter: () => mockRouter }));
jest.mock("@/lib/api", () => ({ api: { get: jest.fn().mockResolvedValue({ data: { results: [] } }) } }));

import { CommandPalette } from "../CommandPalette";

describe("CommandPalette quick-action targets (P-24B)", () => {
  beforeEach(() => {
    mockPush.mockReset();
    localStorage.clear();
  });

  it.each([
    ["Create Coloring Book", "/specialty/coloring-books/new"],
    ["Create Children's Book", "/specialty/childrens-books/new"],
    ["Create Puzzle Book", "/specialty/puzzle-books/new"],
  ])("%s opens %s", (label, href) => {
    render(<CommandPalette open onOpenChange={jest.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: label }));
    expect(mockPush).toHaveBeenCalledWith(href);
  });
});
