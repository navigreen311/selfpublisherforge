/** Types for /api/v1/royalties (P-05). Money arrives as decimal strings. */

export type ImportPlatform = "auto" | "kdp" | "ingram_spark" | "draft2digital";

export interface RoyaltyImportRequest {
  platform: ImportPlatform;
  csv_text: string;
  file_name?: string;
}

export interface RoyaltyImportResult {
  import_batch_id: string;
  platform: string;
  rows_read: number;
  records_imported: number;
  records_created: number;
  records_updated: number;
  records_unchanged: number;
  records_skipped: number;
  errors: string[];
}

export interface MoneyTotal {
  currency: string;
  net_revenue: string;
  gross_revenue: string;
  net_units: number;
  records: number;
}

export interface BreakdownWindow {
  start: string | null;
  end: string | null;
  basis: string;
}

export interface BookBreakdownRow {
  book_ref: string;
  book_id: string | null;
  title: string;
  isbn: string | null;
  asin: string | null;
  currency: string;
  net_revenue: string;
  gross_revenue: string;
  net_units: number;
  platforms: string[];
}

export interface PlatformBreakdownRow {
  platform: string;
  currency: string;
  net_revenue: string;
  gross_revenue: string;
  net_units: number;
  books: number;
  records: number;
}

export interface BookBreakdownResponse {
  window: BreakdownWindow;
  rows: BookBreakdownRow[];
  totals: MoneyTotal[];
}

export interface PlatformBreakdownResponse {
  window: BreakdownWindow;
  rows: PlatformBreakdownRow[];
  totals: MoneyTotal[];
}

export interface MonthlyPoint {
  month: string;
  currency: string;
  net_revenue: string;
  net_units: number;
}

export interface RoyaltySummary {
  window: BreakdownWindow;
  totals: MoneyTotal[];
  monthly: MonthlyPoint[];
  has_data: boolean;
}

export interface RoyaltyWindowParams {
  start?: string;
  end?: string;
}
