import React from "react";
import { render, screen } from "@testing-library/react";
import { axe, toHaveNoViolations } from "jest-axe";

expect.extend(toHaveNoViolations);

let mockPath = "/settings/profile";
jest.mock("next/navigation", () => ({ usePathname: () => mockPath }));
jest.mock("next/link", () => {
  return ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>
      {children}
    </a>
  );
});

import SettingsLayout from "../layout";

describe("Settings layout tabs (P-24B)", () => {
  it.each([
    ["Preferences", "/settings/preferences"],
    ["Webhooks", "/settings/webhooks"],
    ["Privacy", "/settings/privacy"],
  ])("has a %s tab linking to %s", (label, href) => {
    render(<SettingsLayout>content</SettingsLayout>);
    expect(screen.getByRole("link", { name: label })).toHaveAttribute("href", href);
  });

  it("marks the current tab with aria-current", () => {
    mockPath = "/settings/privacy";
    render(<SettingsLayout>content</SettingsLayout>);
    expect(screen.getByRole("link", { name: "Privacy" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Profile" })).not.toHaveAttribute("aria-current");
  });

  it("has a labelled navigation landmark and no axe violations", async () => {
    const { container } = render(<SettingsLayout>content</SettingsLayout>);
    expect(screen.getByRole("navigation", { name: "Settings sections" })).toBeInTheDocument();
    expect(await axe(container)).toHaveNoViolations();
  });
});
