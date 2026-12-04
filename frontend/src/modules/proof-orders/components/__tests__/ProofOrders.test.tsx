/**
 * P-11 proof orders UI. Fails on main: src/modules/proof-orders does not exist
 * there and /proof-orders 404s.
 */
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mockGet = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    interceptors: { request: { use: jest.fn() }, response: { use: jest.fn() } },
  },
}));

const mockPush = jest.fn();
jest.mock("next/navigation", () => ({
  useRouter: () => ({ push: mockPush }),
  useParams: () => ({ id: "order-1" }),
}));

const mockToastError = jest.fn();
jest.mock("sonner", () => ({ toast: { error: (...a: unknown[]) => mockToastError(...a), success: jest.fn() } }));

import { ProofOrdersView } from "../ProofOrdersView";
import { ProofOrderDetailView } from "../ProofOrderDetailView";
import ProofOrdersPage from "@/app/(dashboard)/proof-orders/page";
import ProofOrderDetailPage from "@/app/(dashboard)/proof-orders/[id]/page";
import type { ProofOrderDetail } from "../../types";

function wrap(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

const QUOTE = {
  currency: "USD",
  subtotal: "6.48",
  shipping: "4.99",
  tax: "0.92",
  total: "12.39",
  quoted_at: new Date().toISOString(),
  expires_at: new Date(Date.now() + 86_400_000).toISOString(),
};

function order(overrides: Partial<ProofOrderDetail> = {}): ProofOrderDetail {
  return {
    id: "order-1",
    book_id: "book-1",
    book_title: "The Proof Book",
    export_job_id: "export-1",
    vendor: "lulu",
    status: "draft",
    quantity: 1,
    shipping_level: "MAIL",
    quote: null,
    vendor_order_id: null,
    failure_reason: null,
    created_at: "2026-12-03T10:00:00Z",
    updated_at: "2026-12-03T10:00:00Z",
    vendor_status: null,
    tracking_url: null,
    product_code: null,
    page_count: 120,
    cover_url: "https://x.test/c.pdf",
    shipping_address: {
      name: "Ada Author",
      street1: "1 Test St",
      city: "Springfield",
      postcode: "62701",
      country_code: "US",
      phone_number: "+1 555",
      email: "ada@example.test",
    },
    last_polled_at: null,
    submitted_at: null,
    in_production_at: null,
    shipped_at: null,
    delivered_at: null,
    cancelled_at: null,
    failed_at: null,
    can_cancel: true,
    history: [{ from_status: null, to_status: "draft", occurred_at: "2026-12-03T10:00:00Z", source: "user", detail: "Order created." }],
    ...overrides,
  };
}

function routeGets(map: Record<string, unknown>) {
  mockGet.mockImplementation((url: string) => {
    if (url in map) return Promise.resolve({ data: map[url] });
    return Promise.reject(new Error(`unexpected GET ${url}`));
  });
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe("ProofOrdersView", () => {
  it("explains why ordering is unavailable when no vendor is configured, and offers no form", async () => {
    routeGets({
      "/api/v1/proof-orders/vendor": { configured: false, vendor: "mock", message: "PROOF_VENDOR is 'mock'" },
      "/api/v1/proof-orders": [],
    });
    wrap(<ProofOrdersPage />);
    expect(await screen.findByText("Proof ordering is unavailable")).toBeInTheDocument();
    expect(screen.getByText("PROOF_VENDOR is 'mock'")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New proof order" })).not.toBeInTheDocument();
    expect(await screen.findByText("No proof orders yet.")).toBeInTheDocument();
  });

  it("lists orders with status and quoted total", async () => {
    routeGets({
      "/api/v1/proof-orders/vendor": { configured: true, vendor: "lulu", message: null },
      "/api/v1/proof-orders": [order({ status: "shipped", quote: QUOTE })],
    });
    wrap(<ProofOrdersView />);
    expect(await screen.findByRole("link", { name: "The Proof Book" })).toHaveAttribute("href", "/proof-orders/order-1");
    expect(screen.getByText("Shipped")).toBeInTheDocument();
    expect(screen.getByText("12.39 USD")).toBeInTheDocument();
  });

  it("creates a draft from a print-ready export and opens it", async () => {
    routeGets({
      "/api/v1/proof-orders/vendor": { configured: true, vendor: "lulu", message: null },
      "/api/v1/proof-orders": [],
      "/api/v1/proof-orders/print-exports": [
        { export_job_id: "export-1", book_id: "book-1", book_title: "The Proof Book", page_count: 120, created_at: "2026-12-01T00:00:00Z" },
      ],
    });
    mockPost.mockResolvedValue({ data: order() });
    wrap(<ProofOrdersView />);
    fireEvent.click(await screen.findByRole("button", { name: "New proof order" }));
    const select = await screen.findByLabelText("Book and print-ready export");
    await screen.findByRole("option", { name: /The Proof Book — PDF, 120 pages/ });
    fireEvent.change(select, { target: { value: "export-1" } });
    fireEvent.change(screen.getByLabelText("Cover PDF URL (https)"), { target: { value: "https://x.test/c.pdf" } });
    const fields: [string, string][] = [
      ["Full name", "Ada Author"],
      ["Street address", "1 Test St"],
      ["City", "Springfield"],
      ["Postcode", "62701"],
      ["Country code (2 letters)", "US"],
      ["Phone", "+1 555 0100"],
      ["Email", "ada@example.test"],
    ];
    for (const [label, value] of fields) fireEvent.change(screen.getByLabelText(label), { target: { value } });
    fireEvent.click(screen.getByRole("button", { name: "Create draft" }));

    await waitFor(() => expect(mockPost).toHaveBeenCalled());
    const [url, body] = mockPost.mock.calls[0];
    expect(url).toBe("/api/v1/proof-orders");
    expect(body).toMatchObject({
      book_id: "book-1",
      export_job_id: "export-1",
      quantity: 1,
      shipping_level: "MAIL",
      cover_url: "https://x.test/c.pdf",
      shipping_address: { name: "Ada Author", country_code: "US", street2: null, state_code: null },
    });
    await waitFor(() => expect(mockPush).toHaveBeenCalledWith("/proof-orders/order-1"));
  });

  it("says a PDF export is needed when there are none", async () => {
    routeGets({
      "/api/v1/proof-orders/vendor": { configured: true, vendor: "lulu", message: null },
      "/api/v1/proof-orders": [],
      "/api/v1/proof-orders/print-exports": [],
    });
    wrap(<ProofOrdersView />);
    fireEvent.click(await screen.findByRole("button", { name: "New proof order" }));
    expect(await screen.findByText(/No completed print-ready PDF exports yet/)).toBeInTheDocument();
  });
});

describe("ProofOrderDetailView", () => {
  it("shows the quote before offering submit, and submits the quoted total", async () => {
    routeGets({ "/api/v1/proof-orders/order-1": order() });
    mockPost.mockImplementation((url: string) => {
      if (url.endsWith("/quote")) return Promise.resolve({ data: order({ quote: QUOTE }) });
      if (url.endsWith("/submit"))
        return Promise.resolve({ data: order({ quote: QUOTE, status: "submitted", vendor_order_id: "12345", can_cancel: true }) });
      return Promise.reject(new Error(url));
    });
    wrap(<ProofOrderDetailPage />);
    expect(await screen.findByRole("heading", { name: "The Proof Book" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Submit order/ })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Get quote" }));
    const submit = await screen.findByRole("button", { name: "Submit order for 12.39 USD" });
    expect(screen.getByTestId("proof-quote")).toHaveTextContent("4.99");
    fireEvent.click(submit);
    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith("/api/v1/proof-orders/order-1/submit", { confirm_total: "12.39", currency: "USD" }),
    );
    expect(await screen.findByText("Submitted")).toBeInTheDocument();
  });

  it("shows the failure reason and history, and no cancel once production started", async () => {
    routeGets({
      "/api/v1/proof-orders/order-1": order({
        status: "failed",
        can_cancel: false,
        failure_reason: "The print vendor rejected the order: bad postcode",
        history: [
          { from_status: null, to_status: "draft", occurred_at: "2026-12-03T10:00:00Z", source: "user", detail: null },
          { from_status: "draft", to_status: "failed", occurred_at: "2026-12-03T10:01:00Z", source: "vendor", detail: "bad postcode" },
        ],
      }),
    });
    wrap(<ProofOrderDetailView id="order-1" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("bad postcode");
    expect(screen.getByTestId("proof-history")).toHaveTextContent("Failed");
    expect(screen.queryByRole("button", { name: "Cancel order" })).not.toBeInTheDocument();
  });

  it("cancels a submitted order and surfaces an API refusal", async () => {
    routeGets({ "/api/v1/proof-orders/order-1": order({ status: "submitted", vendor_order_id: "12345" }) });
    mockPost.mockRejectedValue(new Error("The print vendor refused the cancellation"));
    wrap(<ProofOrderDetailView id="order-1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Cancel order" }));
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/api/v1/proof-orders/order-1/cancel"));
    await waitFor(() => expect(mockToastError).toHaveBeenCalledWith("The print vendor refused the cancellation"));
    expect(screen.getByRole("button", { name: "Check status now" })).toBeInTheDocument();
  });

  it("offers delivery confirmation and tracking for a shipped order", async () => {
    routeGets({
      "/api/v1/proof-orders/order-1": order({
        status: "shipped",
        can_cancel: false,
        vendor_order_id: "12345",
        vendor_status: "SHIPPED",
        tracking_url: "https://tracking.example.test/1Z",
      }),
    });
    mockPost.mockResolvedValue({ data: order({ status: "delivered", can_cancel: false }) });
    wrap(<ProofOrderDetailView id="order-1" />);
    expect(await screen.findByRole("link", { name: "Track shipment" })).toHaveAttribute("href", "https://tracking.example.test/1Z");
    fireEvent.click(screen.getByRole("button", { name: "I received it" }));
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/api/v1/proof-orders/order-1/mark-delivered"));
    expect(await screen.findByText("Delivered")).toBeInTheDocument();
  });
});
