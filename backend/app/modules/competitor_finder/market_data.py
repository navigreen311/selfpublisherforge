"""Market-data lookups for tracked competitors, through market_intelligence.

This module only *calls* the market_intelligence Amazon client; it never
builds its own data. The rule it enforces is the one the audit asked for:
a lookup either comes back from a real source, or it says it is unavailable.
Synthetic data (the development mock client) is reported as unavailable and
is never stored on a tracked competitor as if it were real.

How the source is recognised, in order:

1. a ``data_source`` attribute on the returned item or on the client (the
   market_intelligence package may add one);
2. otherwise the client's class: ``Mock*`` is synthetic, ``Live*`` is live.

Anything that is not recognisably live is treated as unavailable.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

# Source labels that mean "not real market data".
_NOT_REAL_SOURCES = frozenset(
    {"mock", "synthetic", "demo", "sample", "fixture", "placeholder", "unavailable", "none", "unknown", "not_connected"}
)

UNAVAILABLE = "unavailable"


@dataclass
class ProductLookup:
    """The outcome of one product lookup."""

    data_source: str
    product: Any | None = None
    reason: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def available(self) -> bool:
        return self.data_source != UNAVAILABLE


def _source_of(obj: Any) -> str | None:
    value = getattr(obj, "data_source", None)
    if isinstance(value, str) and value.strip():
        return value.strip().lower()
    # Enum-like values
    inner = getattr(value, "value", None)
    if isinstance(inner, str) and inner.strip():
        return inner.strip().lower()
    return None


def client_data_source(client: Any) -> str:
    """Classify a market client as a real source label or ``unavailable``."""
    declared = _source_of(client)
    if declared is not None:
        return UNAVAILABLE if declared in _NOT_REAL_SOURCES else declared
    name = type(client).__name__.lower()
    if "mock" in name or "fake" in name or "synthetic" in name or "stub" in name:
        return UNAVAILABLE
    if "live" in name:
        return "live"
    return UNAVAILABLE


def _get_client() -> tuple[Any | None, str | None]:
    try:
        from app.modules.market_intelligence.amazon_client import get_amazon_client

        return get_amazon_client(), None
    except Exception as exc:  # - any failure to build a client means "unavailable"
        logger.warning("Market data client unavailable: %s", exc)
        return None, "market data client could not be created"


def _item_source(item: Any, client_source: str) -> str:
    declared = _source_of(item)
    if declared is not None:
        return UNAVAILABLE if declared in _NOT_REAL_SOURCES else declared
    return client_source


_NO_SOURCE_REASON = (
    "Live market data is not configured (no Amazon Product Advertising API credentials), " "so nothing was looked up."
)


async def lookup_product(asin: str, marketplace: str = "US") -> ProductLookup:
    """Look up one product by ASIN. Never returns synthetic data as available."""
    client, err = _get_client()
    if client is None:
        return ProductLookup(data_source=UNAVAILABLE, reason=err)
    source = client_data_source(client)
    if source == UNAVAILABLE:
        return ProductLookup(data_source=UNAVAILABLE, reason=_NO_SOURCE_REASON)
    try:
        product = await client.get_product_detail(asin, marketplace=marketplace)
    except Exception as exc:  # - upstream errors become "unavailable", not a 500
        logger.warning("Market lookup for %s failed: %s", asin, exc)
        return ProductLookup(data_source=UNAVAILABLE, reason="the market data source returned an error")
    if product is None:
        return ProductLookup(data_source=source, product=None, reason="not found")
    item_source = _item_source(product, source)
    if item_source == UNAVAILABLE:
        return ProductLookup(data_source=UNAVAILABLE, reason=_NO_SOURCE_REASON)
    return ProductLookup(data_source=item_source, product=product)


async def search_first_asin(title: str, marketplace: str = "US") -> ProductLookup:
    """Find the best match for a title. Unavailable without a live source."""
    client, err = _get_client()
    if client is None:
        return ProductLookup(data_source=UNAVAILABLE, reason=err)
    source = client_data_source(client)
    if source == UNAVAILABLE:
        return ProductLookup(data_source=UNAVAILABLE, reason=_NO_SOURCE_REASON)
    try:
        results = await client.search_products(title, marketplace=marketplace, max_results=1)
    except Exception as exc:
        logger.warning("Market title search failed: %s", exc)
        return ProductLookup(data_source=UNAVAILABLE, reason="the market data source returned an error")
    if not results:
        return ProductLookup(data_source=source, product=None, reason="not found")
    first = results[0]
    item_source = _item_source(first, source)
    if item_source == UNAVAILABLE:
        return ProductLookup(data_source=UNAVAILABLE, reason=_NO_SOURCE_REASON)
    return ProductLookup(data_source=item_source, product=first)


__all__ = [
    "UNAVAILABLE",
    "ProductLookup",
    "client_data_source",
    "lookup_product",
    "search_first_asin",
]
