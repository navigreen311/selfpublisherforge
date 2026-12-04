/** Types mirroring backend/app/modules/series_analytics/schemas.py. */

export type ReadThroughState = "ok" | "insufficient_data";
export type DataSource = "sales_data" | "royalty_records" | "none";

export interface SeriesBook {
  position: number;
  book_id: string;
  title: string;
  kenp_page_count: number | null;
}

export interface SeriesMethod {
  readers: string;
  read_through_from_book_one: string;
  read_through_from_previous: string;
  window: string;
  data_source: string;
  minimum_book_one_readers: number;
  notes: string[];
}

export interface BookStep {
  position: number;
  book_id: string;
  title: string;
  units: number;
  kenp_pages_read: number;
  readers: number | null;
  read_through_from_book_one: number | null;
  read_through_from_previous: number | null;
  state: ReadThroughState;
  reason: string | null;
}

export interface WindowResult {
  start: string;
  end: string;
  data_source: DataSource;
  state: ReadThroughState;
  reason: string | null;
  book_one_readers: number | null;
  series_read_through: number | null;
  steps: BookStep[];
}

export interface SeriesSummary {
  id: string;
  name: string;
  book_type: string;
  book_count: number;
}

export interface ReadThroughResponse {
  series: SeriesSummary;
  method: SeriesMethod;
  books: SeriesBook[];
  state: ReadThroughState;
  reason: string | null;
  latest: WindowResult;
  trend: WindowResult[];
}

export interface SeriesListItem extends SeriesSummary {
  state: ReadThroughState;
  reason: string | null;
  series_read_through: number | null;
  window_days: number;
}

export interface SeriesListResponse {
  items: SeriesListItem[];
  method: SeriesMethod;
}

export interface SeriesBooksResponse {
  series: SeriesSummary;
  books: SeriesBook[];
}

export interface CandidateBook {
  book_id: string;
  title: string;
  kenp_page_count: number | null;
}
