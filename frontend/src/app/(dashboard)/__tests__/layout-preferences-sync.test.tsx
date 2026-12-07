import React from "react";
import { render, screen } from "@testing-library/react";

jest.mock("@/components/layout/sidebar", () => ({ Sidebar: () => null }));
jest.mock("@/components/layout/header", () => ({ Header: () => null }));
jest.mock("@/components/layout/mobile-nav", () => ({ MobileNav: () => null }));
jest.mock("@/components/shared/KeyboardShortcutsProvider", () => ({ KeyboardShortcutsProvider: () => null }));
jest.mock("@/components/ui/breadcrumb", () => ({ Breadcrumb: () => null }));
jest.mock("@/modules/preferences/components/PreferencesSync", () => ({
  PreferencesSync: () => <span data-testid="preferences-sync" />,
}));

import DashboardLayout from "../layout";

describe("dashboard layout (P-24B)", () => {
  it("mounts PreferencesSync once for every dashboard page", () => {
    render(
      <DashboardLayout>
        <p>page</p>
      </DashboardLayout>
    );
    expect(screen.getAllByTestId("preferences-sync")).toHaveLength(1);
  });
});
