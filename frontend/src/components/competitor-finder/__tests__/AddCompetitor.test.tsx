import React from "react";
import { render, screen } from "@testing-library/react";
import { axe, toHaveNoViolations } from "jest-axe";

expect.extend(toHaveNoViolations);

jest.mock("@/modules/competitors/hooks", () => ({
  useAddCompetitor: () => ({ mutate: jest.fn(), isPending: false, isError: false, error: null }),
}));

import { AddCompetitor } from "../AddCompetitor";

describe("AddCompetitor (P-24B)", () => {
  it("offers no 'Import from Project' button, which did nothing", () => {
    render(<AddCompetitor />);
    expect(screen.queryByRole("button", { name: /import from project/i })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /add/i })).toBeInTheDocument();
  });

  it("labels the competitor input for assistive technology", async () => {
    const { container } = render(<AddCompetitor />);
    expect(screen.getByRole("textbox", { name: /asin|title|url|amazon/i })).toBeInTheDocument();
    expect(await axe(container)).toHaveNoViolations();
  });
});
