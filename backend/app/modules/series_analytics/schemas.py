"""Pydantic schemas for series read-through analytics (P-10 / roadmap P-25)."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Literal

from pydantic import BaseModel, Field

State = Literal["ok", "insufficient_data"]
DataSource = Literal["sales_data", "royalty_records", "none"]


class SeriesBook(BaseModel):
    """A book at its position in the series (1 = first)."""

    position: int
    book_id: uuid.UUID
    title: str
    kenp_page_count: int | None = Field(
        None, description="KENP page count read from the book's metadata; needed to normalise KENP pages."
    )


class Method(BaseModel):
    """How every number in the response was produced. Shown verbatim in the UI."""

    readers: str
    read_through_from_book_one: str
    read_through_from_previous: str
    window: str
    data_source: str
    minimum_book_one_readers: int
    notes: list[str]


class BookStep(BaseModel):
    position: int
    book_id: uuid.UUID
    title: str
    units: int
    kenp_pages_read: int
    readers: float | None
    read_through_from_book_one: float | None
    read_through_from_previous: float | None
    state: State
    reason: str | None = None


class WindowResult(BaseModel):
    start: dt.date = Field(description="First day of the window (inclusive).")
    end: dt.date = Field(description="Last day of the window (inclusive).")
    data_source: DataSource
    state: State
    reason: str | None = None
    book_one_readers: float | None
    series_read_through: float | None = Field(
        None, description="Read-through from book 1 to the last book in the series, when computable."
    )
    steps: list[BookStep]


class SeriesSummary(BaseModel):
    id: uuid.UUID
    name: str
    book_type: str
    book_count: int


class ReadThroughResponse(BaseModel):
    series: SeriesSummary
    method: Method
    books: list[SeriesBook]
    state: State = Field(description="State of the most recent window.")
    reason: str | None = None
    latest: WindowResult
    trend: list[WindowResult] = Field(description="Consecutive windows, oldest first; the last one is `latest`.")


class SeriesListItem(SeriesSummary):
    state: State
    reason: str | None = None
    series_read_through: float | None
    window_days: int


class SeriesListResponse(BaseModel):
    items: list[SeriesListItem]
    method: Method


class SeriesBooksUpdate(BaseModel):
    book_ids: list[uuid.UUID] = Field(
        ..., max_length=100, description="The series' books in reading order; index 0 is book 1."
    )


class SeriesBooksResponse(BaseModel):
    series: SeriesSummary
    books: list[SeriesBook]


class CandidateBook(BaseModel):
    book_id: uuid.UUID
    title: str
    kenp_page_count: int | None


class CandidateBooksResponse(BaseModel):
    items: list[CandidateBook]
