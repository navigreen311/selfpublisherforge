import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { NextIntlClientProvider } from "next-intl";
import adminMessages from "@/messages/en/admin.json";

const mockGet = jest.fn();

jest.mock("@/lib/api", () => ({
  api: { get: (...args: unknown[]) => mockGet(...args) },
}));

import { BillingOverview } from "../BillingOverview";

const OVERVIEW = {
  org_id: "org-b",
  plan_tier: "pro",
  plan_name: "Pro",
  plan_price: 79,
  subscription_status: "active",
  stripe_subscription_id: "sub_b",
  has_stripe_customer: true,
  cancel_at_period_end: false,
  current_period_start: null,
  next_billing: "2027-01-03T00:00:00Z",
  usage: {
    projects: { used: 3, limit: 25, percentage: 12, basis: "projects not deleted (projects.deleted_at IS NULL)" },
    ai_generations_today: { used: 7, limit: 200, percentage: 3.5, basis: "agent tasks that consumed LLM tokens" },
    ai_tokens_month: { used: 12500, limit: null, percentage: null, basis: "LLM tokens used by agent tasks" },
  },
  invoices: [
    {
      id: "inv-1",
      amount: 79,
      currency: "USD",
      description: "Pro plan",
      status: "paid",
      period_start: null,
      period_end: null,
      pdf_url: null,
      created_at: "2026-12-01T00:00:00Z",
    },
  ],
};

function renderOverview(orgId?: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <NextIntlClientProvider locale="en" messages={{ admin: adminMessages }}>
      <QueryClientProvider client={qc}>
        <BillingOverview orgId={orgId} />
      </QueryClientProvider>
    </NextIntlClientProvider>
  );
}

describe("BillingOverview", () => {
  beforeEach(() => jest.clearAllMocks());

  it("renders the plan, subscription, usage with its basis, and invoices from the API", async () => {
    mockGet.mockResolvedValue({ data: OVERVIEW });
    renderOverview("org-b");

    expect(await screen.findByText("Pro · $79.00/month (list price)")).toBeInTheDocument();
    expect(mockGet).toHaveBeenCalledWith("/api/v1/admin/billing", { params: { org_id: "org-b" } });
    expect(screen.getByText("active")).toBeInTheDocument();
    expect(screen.getByText("3 / 25")).toBeInTheDocument();
    expect(screen.getByText("7 / 200")).toBeInTheDocument();
    expect(screen.getByText("12.5K / unlimited")).toBeInTheDocument();
    expect(screen.getByText("projects not deleted (projects.deleted_at IS NULL)")).toBeInTheDocument();
    expect(screen.getByText("Pro plan")).toBeInTheDocument();
    expect(screen.getByText("79.00 USD")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Manage subscription" })).toHaveAttribute("href", "/settings/billing");
  });

  it("asks for the admin's own org when no org is given, and shows an error state", async () => {
    mockGet.mockRejectedValue(new Error("boom"));
    renderOverview();
    expect(await screen.findByRole("alert")).toHaveTextContent("Failed to load billing information");
    expect(mockGet).toHaveBeenCalledWith("/api/v1/admin/billing", { params: undefined });
  });
});
