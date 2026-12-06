"""P-10: pure helpers behind the series read-through method.

Fails on main: ``app.modules.series_analytics.service`` does not exist there.
"""

from __future__ import annotations

import datetime as dt
import itertools

import pytest

from app.modules.series_analytics import service


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        (None, None),
        ("not a dict", None),
        ({}, None),
        ({"kenp_page_count": 312}, 312),
        ({"kenpc": "250"}, 250),
        ({"page_count": 180}, 180),
        ({"kenp_page_count": 0, "page_count": 180}, 180),  # zero is "unknown", fall through
        ({"kenp_page_count": "abc"}, None),
        ({"kenp_page_count": True}, None),  # a bool is not a page count
        ({"kenp_page_count": -5}, None),
    ],
)
def test_page_count(metadata, expected):
    assert service._page_count(metadata) == expected


def test_ratio_refuses_missing_or_zero_denominator():
    assert service._ratio(5, 10) == 0.5
    assert service._ratio(None, 10) is None
    assert service._ratio(5, None) is None
    assert service._ratio(5, 0) is None
    assert service._ratio(1, 3) == 0.3333


def test_window_bounds_are_consecutive_inclusive_and_oldest_first():
    bounds = service._bounds(dt.date(2026, 11, 30), 30, 3)
    assert bounds == [
        (dt.date(2026, 9, 2), dt.date(2026, 10, 1)),
        (dt.date(2026, 10, 2), dt.date(2026, 10, 31)),
        (dt.date(2026, 11, 1), dt.date(2026, 11, 30)),
    ]
    for (_, last), (first, _) in itertools.pairwise(bounds):
        assert first == last + dt.timedelta(days=1)
    assert all((last - first).days + 1 == 30 for first, last in bounds)


def test_method_states_its_basis():
    m = service.method()
    assert m.minimum_book_one_readers == service.MIN_BOOK_ONE_READERS
    assert "same window" in m.read_through_from_book_one
    assert "never both" in m.data_source
