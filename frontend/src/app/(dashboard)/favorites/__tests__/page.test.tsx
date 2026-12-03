import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mockGet = jest.fn();
const mockDelete = jest.fn();
jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
    patch: jest.fn().mockResolvedValue({ data: {} }),
  },
}));
jest.mock("next/navigation", () => ({
  useRouter: () => ({ replace: jest.fn(), push: jest.fn() }),
  usePathname: () => "/favorites",
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

import FavoritesPage from "../page";

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <FavoritesPage />
    </QueryClientProvider>
  );
}

const FAVS = [
  { id: "f1", item_type: "project", item_id: "p1", label: "Dragon Saga", href: "/projects/p1", created_at: null },
  { id: "f2", item_type: "page", item_id: "/royalties", label: "Royalties", href: "/royalties", created_at: null },
];

describe("FavoritesPage", () => {
  beforeEach(() => {
    mockGet.mockReset();
    mockDelete.mockReset();
  });

  it("lists the user's favorites from the server with links", async () => {
    mockGet.mockImplementation((url: string) =>
      Promise.resolve({ data: url === "/api/v1/preferences/favorites" ? FAVS : {} })
    );
    renderPage();
    expect(screen.getByRole("heading", { name: /Favorites/ })).toBeInTheDocument();
    const link = await screen.findByRole("link", { name: "Dragon Saga" });
    expect(link).toHaveAttribute("href", "/projects/p1");
    expect(screen.getByRole("link", { name: "Royalties" })).toHaveAttribute("href", "/royalties");
  });

  it("shows the empty state", async () => {
    mockGet.mockResolvedValue({ data: [] });
    renderPage();
    expect(await screen.findByText(/Nothing pinned yet/)).toBeInTheDocument();
  });

  it("unpins an item", async () => {
    mockGet.mockImplementation((url: string) =>
      Promise.resolve({ data: url === "/api/v1/preferences/favorites" ? FAVS : {} })
    );
    mockDelete.mockResolvedValue({});
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Remove Dragon Saga from favorites" }));
    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith("/api/v1/preferences/favorites/f1"));
  });
});
