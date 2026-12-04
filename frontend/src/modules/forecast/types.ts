/** Types for /api/v1/forecast (P-05). Projected figures are null when there is not enough data. */

export interface MonthAmount {
  month: string;
  net_revenue: string;
}

export interface InputWindow {
  start: string;
  end: string;
  months: number;
}

export interface Forecast {
  status: "ok" | "insufficient_data";
  currency: string;
  method: string;
  method_description: string;
  window_months_requested: number;
  min_history_months: number;
  input_window: InputWindow | null;
  months_of_history: number;
  history: MonthAmount[];
  projections: MonthAmount[] | null;
  projected_total: string | null;
  trend_per_month: string | null;
  message: string | null;
}

export interface PortfolioForecast extends Forecast {
  scope: "portfolio";
  available_currencies: string[];
}

export interface BookForecast extends Forecast {
  book_ref: string;
  book_id: string | null;
  title: string;
}

export interface BookForecasts {
  currency: string;
  method: string;
  method_description: string;
  window_months_requested: number;
  horizon_months: number;
  min_history_months: number;
  portfolio_window_end: string | null;
  books: BookForecast[];
  available_currencies: string[];
}

export interface ForecastParams {
  currency: string;
  window_months: number;
  horizon_months: number;
}
