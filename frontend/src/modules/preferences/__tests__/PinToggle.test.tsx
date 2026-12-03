import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockDelete = jest.fn();
jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
  },
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

import { PinToggle } from "../components/PinToggle";

function renderToggle(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

const FAV = {
  id: "fav-1",
  item_type: "project",
  item_id: "p-1",
  label: "My Project",
  href: "/projects/p-1",
  created_at: null,
};

describe("PinToggle", () => {
  beforeEach(() => {
    mockGet.mockReset();
    mockPost.mockReset();
    mockDelete.mockReset();
  });

  it("asks the server whether the item is pinned", async () => {
    mockGet.mockResolvedValue({ data: { pinned: false, favorite: null } });
    renderToggle(<PinToggle itemType="project" itemId="p-1" />);
    await waitFor(() =>
      expect(mockGet).toHaveBeenCalledWith("/api/v1/preferences/favorites/lookup", {
        params: { item_type: "project", item_id: "p-1" },
      })
    );
    const btn = await screen.findByRole("button", { name: "Pin" });
    expect(btn).toHaveAttribute("aria-pressed", "false");
  });

  it("pins an unpinned item", async () => {
    mockGet.mockResolvedValue({ data: { pinned: false, favorite: null } });
    mockPost.mockResolvedValue({ data: FAV });
    renderToggle(<PinToggle itemType="page" itemId="/royalties" label="Royalties" />);
    const btn = await screen.findByRole("button", { name: "Pin" });
    await waitFor(() => expect(btn).not.toBeDisabled());
    fireEvent.click(btn);
    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith("/api/v1/preferences/favorites", {
        item_type: "page",
        item_id: "/royalties",
        label: "Royalties",
      })
    );
    expect(mockDelete).not.toHaveBeenCalled();
  });

  it("unpins a pinned item by its favorite id", async () => {
    mockGet.mockResolvedValue({ data: { pinned: true, favorite: FAV } });
    mockDelete.mockResolvedValue({});
    renderToggle(<PinToggle itemType="project" itemId="p-1" />);
    const btn = await screen.findByRole("button", { name: "Unpin" });
    expect(btn).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(btn);
    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith("/api/v1/preferences/favorites/fav-1"));
    expect(mockPost).not.toHaveBeenCalled();
  });
});
