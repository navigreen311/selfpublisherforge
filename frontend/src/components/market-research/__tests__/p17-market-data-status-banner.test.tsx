/**
 * P-17: the market page says when Amazon data is not connected (or is sample).
 *
 * Fails on main: there was no status endpoint and no banner; un-configured
 * deployments showed synthetic data as if it were Amazon's.
 */
import React from "react";
import { screen } from "@testing-library/react";
import { render } from "@/test-utils";

const mockStatus = jest.fn();
jest.mock("@/modules/market/hooks", () => ({
  useMarketDataStatus: () => mockStatus(),
}));

import { MarketDataStatusBanner } from "../MarketDataStatusBanner";

describe("MarketDataStatusBanner", () => {
  it("says market data is not connected", () => {
    mockStatus.mockReturnValue({
      data: { data_source: "not_connected", connected: false, message: "x" },
    });
    render(<MarketDataStatusBanner />);
    const banner = screen.getByTestId("market-data-status");
    expect(banner).toHaveAttribute("data-source", "not_connected");
    expect(screen.getByText("Amazon market data is not connected")).toBeInTheDocument();
    expect(screen.getByText(/no market figures/)).toBeInTheDocument();
  });

  it("labels sample data as not Amazon data", () => {
    mockStatus.mockReturnValue({ data: { data_source: "sample", connected: true, message: "x" } });
    render(<MarketDataStatusBanner />);
    expect(screen.getByText("Sample data")).toBeInTheDocument();
    expect(screen.getByText(/not Amazon data/)).toBeInTheDocument();
  });

  it("renders nothing when connected to PA-API or while unknown", () => {
    mockStatus.mockReturnValue({ data: { data_source: "amazon_paapi", connected: true, message: "x" } });
    const { container, rerender } = render(<MarketDataStatusBanner />);
    expect(container).toBeEmptyDOMElement();
    mockStatus.mockReturnValue({ data: undefined });
    rerender(<MarketDataStatusBanner />);
    expect(container).toBeEmptyDOMElement();
  });
});
