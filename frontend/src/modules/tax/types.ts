/** Types for /api/v1/tax (P-05). Money arrives as decimal strings. */

export interface Expense {
  id: string;
  category: string;
  description: string;
  vendor: string | null;
  amount: string;
  currency: string;
  expense_date: string;
  tax_year: number;
  book_id: string | null;
  notes: string | null;
  created_at: string;
  updated_at: string;
}

export interface ExpenseInput {
  category: string;
  description: string;
  vendor?: string | null;
  amount: string;
  currency: string;
  expense_date: string;
  notes?: string | null;
}

export interface CategoryTotal {
  category: string;
  currency: string;
  amount: string;
  count: number;
}

export interface ExpenseList {
  tax_year: number;
  items: Expense[];
  totals_by_category: CategoryTotal[];
  disclaimer: string;
}

export interface QuarterEstimate {
  quarter: number;
  period_start: string;
  period_end: string;
  due_date: string;
  income: string;
  expenses: string;
  net_profit: string;
  estimated_payment: string;
}

export interface ExcludedCurrency {
  currency: string;
  royalty_records: number;
  expenses: number;
}

export interface QuarterlyEstimates {
  tax_year: number;
  currency: string;
  assumed_rate: string;
  rate_source: "default" | "user";
  method: string;
  quarters: QuarterEstimate[];
  annual_income: string;
  annual_expenses: string;
  annual_net_profit: string;
  annual_estimated_payment: string;
  excluded_currencies: ExcludedCurrency[];
  has_data: boolean;
  disclaimer: string;
}

export interface EstimateParams {
  tax_year: number;
  currency: string;
  /** Fraction, e.g. "0.25"; omitted = the server's stated placeholder. */
  assumed_rate?: string;
}
