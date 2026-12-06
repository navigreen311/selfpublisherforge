"""Draft2Digital API client for royalty and catalog data.

Provides a structured ``D2DClient`` that communicates with the Draft2Digital
partner API using Bearer-token authentication and async HTTP via ``httpx``.

The factory function ``get_d2d_client()`` inspects application settings and
returns a configured client instance, or ``None`` when credentials are absent.

UNVERIFIED CONTRACT -- read before relying on this client
---------------------------------------------------------
Draft2Digital publishes no public sales/payout reporting API. The base URL
(``DEFAULT_BASE_URL``), the ``/payouts/reports`` and ``/books`` paths and the
response field names were written without vendor documentation or
credentials and have never been exercised against Draft2Digital;
``API_CONTRACT_STATUS`` says so in code. The respx tests in
``tests/unit/test_p05_vendor_contracts.py`` replay
``tests/fixtures/royalty_imports/vendor_api/d2d_*.json``: they pin the shape
this client assumes, they are not recordings of the real service. The CSV
import is the supported path for Draft2Digital data.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from datetime import time as dt_time
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Custom exception
# ---------------------------------------------------------------------------


class D2DError(Exception):
    """Raised when a Draft2Digital API request fails in a non-recoverable way.

    Attributes:
        status_code: HTTP status code returned by the API, if available.
        detail: Human-readable description of what went wrong.
    """

    def __init__(
        self,
        detail: str = "Draft2Digital API error",
        *,
        status_code: int | None = None,
    ) -> None:
        self.detail = detail
        self.status_code = status_code
        super().__init__(detail)


# HTTP status codes eligible for automatic retry.
_RETRIABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})

# GUESSED: not taken from vendor documentation (see the module docstring).
DEFAULT_BASE_URL = "https://api.draft2digital.com/v1"
API_CONTRACT_STATUS = "unverified"


# ---------------------------------------------------------------------------
# D2D API Client
# ---------------------------------------------------------------------------


class D2DClient:
    """Async client for the Draft2Digital partner API.

    Authenticates with a Bearer token and provides methods to retrieve
    royalty reports and the published book catalog.  Transient failures
    (server errors, rate-limiting, timeouts) are retried automatically
    with exponential backoff.

    Args:
        api_key: Draft2Digital API key used as a Bearer token.
        base_url: Root URL for the D2D API (default: production endpoint).
    """

    _USER_AGENT = "SelfPublisherForge/0.1.0"
    _MAX_RETRIES = 3
    _REQUEST_TIMEOUT = 30.0  # seconds

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        if not api_key:
            raise ValueError("api_key must be a non-empty string")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")

    # -- Internal helpers ---------------------------------------------------

    def _build_headers(self) -> dict[str, str]:
        """Return default headers for every D2D API request."""
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
            "User-Agent": self._USER_AGENT,
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Execute an HTTP request against the D2D API with retry.

        Retries up to ``_MAX_RETRIES`` times on retriable status codes and
        network errors, using exponential backoff (1 s, 2 s, 4 s).

        Args:
            method: HTTP method (``"GET"``, ``"POST"``, etc.).
            path: URL path relative to ``base_url`` (e.g. ``"/payouts/reports"``).
            params: Optional query-string parameters.

        Returns:
            Parsed JSON response body (dict or list).

        Raises:
            D2DError: On non-retriable client errors (4xx excluding 429) or
                after all retry attempts are exhausted.
        """
        url = f"{self._base_url}{path}"
        headers = self._build_headers()
        last_exc: Exception | None = None

        for attempt in range(self._MAX_RETRIES):
            try:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(self._REQUEST_TIMEOUT),
                ) as client:
                    response = await client.request(
                        method,
                        url,
                        headers=headers,
                        params=params,
                    )

                if response.status_code == 200:
                    return response.json()  # type: ignore[no-any-return]

                # Retriable server / rate-limit errors
                if response.status_code in _RETRIABLE_STATUS_CODES:
                    logger.warning(
                        "D2D API %s %s returned %d on attempt %d/%d: %s",
                        method,
                        path,
                        response.status_code,
                        attempt + 1,
                        self._MAX_RETRIES,
                        response.text[:500],
                    )
                    last_exc = D2DError(
                        f"D2D API error: HTTP {response.status_code}",
                        status_code=response.status_code,
                    )
                else:
                    # Non-retriable client errors (400, 401, 403, etc.)
                    logger.error(
                        "D2D API %s %s returned non-retriable status %d: %s",
                        method,
                        path,
                        response.status_code,
                        response.text[:500],
                    )
                    raise D2DError(
                        f"D2D API error: HTTP {response.status_code}",
                        status_code=response.status_code,
                    )

            except httpx.TimeoutException as exc:
                logger.warning(
                    "D2D API request %s %s timed out on attempt %d/%d: %s",
                    method,
                    path,
                    attempt + 1,
                    self._MAX_RETRIES,
                    exc,
                )
                last_exc = exc

            except httpx.RequestError as exc:
                logger.warning(
                    "D2D API request %s %s failed on attempt %d/%d: %s",
                    method,
                    path,
                    attempt + 1,
                    self._MAX_RETRIES,
                    exc,
                )
                last_exc = exc

            # Exponential backoff: 1 s, 2 s, 4 s
            if attempt < self._MAX_RETRIES - 1:
                backoff = 2**attempt
                logger.debug("Retrying D2D API request in %ds ...", backoff)
                await asyncio.sleep(backoff)

        raise D2DError(
            f"D2D API request failed after {self._MAX_RETRIES} attempts: {last_exc}",
        )

    # -- Response normalisation ---------------------------------------------

    @staticmethod
    def _normalise_royalty_entry(
        entry: dict[str, Any],
        period_start: date | None = None,
        period_end: date | None = None,
    ) -> dict[str, Any]:
        """Convert one raw D2D payout entry into a ``royalty_records`` row dict.

        The output has the same keys the CSV importer produces (``platform``,
        ``marketplace``, ``title``, ``isbn``, ``format_type``, ``units_*``,
        ``net_revenue`` as ``Decimal``, ``period_start``/``period_end`` as
        aware timestamps), so it goes through the same natural-key upsert.
        ``channel`` is kept as an alias of ``marketplace``.

        It used to return ``{title, isbn, units, revenue(float), channel}``,
        which the sync then indexed by ``period_start`` -- a KeyError on every
        row, swallowed, so a D2D sync never stored anything.
        """
        title = entry.get("title") or entry.get("bookTitle") or "Unknown"
        units_sold = int(entry.get("unitsSold", 0) or entry.get("units", 0) or 0)
        units_refunded = int(entry.get("unitsRefunded", 0) or 0)

        amount = (
            entry.get("royaltyAmount")
            or entry.get("royalties")
            or entry.get("netRevenue")
            or entry.get("payout")
            or entry.get("earnings")
            or 0
        )
        try:
            revenue = Decimal(str(amount).replace("$", "").replace(",", "")).quantize(Decimal("0.01"))
        except InvalidOperation as exc:
            raise ValueError(f"unparseable payout amount {amount!r}") from exc
        currency = (entry.get("currency") or "USD").upper()[:3]
        isbn = entry.get("isbn") or entry.get("isbn13") or None

        retailer = entry.get("retailer") or entry.get("channel") or entry.get("marketplace") or "Draft2Digital"
        fmt = (entry.get("format") or "ebook").lower()
        if fmt not in ("ebook", "paperback", "hardcover", "audiobook"):
            fmt = "ebook"

        start = period_start
        if entry.get("periodStart"):
            start = date.fromisoformat(str(entry["periodStart"])[:10])
        if start is None:
            raise ValueError("payout entry has no reporting period")
        end = period_end or start
        if entry.get("periodEnd"):
            end = date.fromisoformat(str(entry["periodEnd"])[:10])

        return {
            "platform": "draft2digital",
            "marketplace": str(retailer)[:100],
            "channel": str(retailer)[:100],
            "title": str(title)[:500],
            "isbn": isbn,
            "asin": None,
            "format_type": fmt,
            "units_sold": max(units_sold, 0),
            "units_refunded": units_refunded,
            "net_units": units_sold - units_refunded,
            "list_price": Decimal("0.00"),
            "royalty_rate": Decimal("0.0000"),
            "gross_revenue": revenue,
            "net_revenue": revenue,
            "currency": currency,
            "period_start": datetime.combine(start, dt_time.min, tzinfo=UTC),
            "period_end": datetime.combine(end, dt_time.min, tzinfo=UTC) + timedelta(days=1),
            "raw_data": entry,
        }

    @staticmethod
    def _normalise_book_entry(entry: dict[str, Any]) -> dict[str, Any]:
        """Convert a single raw D2D book/catalog entry to the internal format.

        Returns a dict with keys: title, isbn, author, format, status, channels.
        """
        return {
            "title": entry.get("title") or entry.get("bookTitle", "Unknown"),
            "isbn": entry.get("isbn") or entry.get("isbn13") or "",
            "author": entry.get("author") or entry.get("authorName", ""),
            "format": (entry.get("format", "ebook") or "ebook").lower(),
            "status": entry.get("status", "unknown"),
            "channels": entry.get("channels") or entry.get("retailers") or [],
        }

    # -- Public interface ---------------------------------------------------

    async def fetch_royalties(
        self,
        start_date: date,
        end_date: date,
    ) -> list[dict]:
        """Fetch royalty / payout reports from the D2D API.

        Requests payout data for the date range ``[start_date, end_date]``
        and normalises each entry into the internal record format with keys:
        ``title``, ``isbn``, ``units``, ``revenue``, ``currency``, ``channel``.

        Args:
            start_date: Inclusive start of the reporting period.
            end_date: Inclusive end of the reporting period.

        Returns:
            A list of normalised royalty-record dicts, possibly empty if the
            API returns no data for the requested period.

        Raises:
            D2DError: On non-retriable HTTP errors or exhausted retries.
        """
        params: dict[str, str] = {
            "startDate": start_date.isoformat(),
            "endDate": end_date.isoformat(),
        }

        logger.info(
            "Fetching D2D royalties for period %s to %s",
            params["startDate"],
            params["endDate"],
        )

        data = await self._request("GET", "/payouts/reports", params=params)

        # The API may return a top-level list or a dict with a key.
        if isinstance(data, list):
            payout_items = data
        else:
            payout_items = data.get("payouts") or data.get("reports") or data.get("sales") or []

        if not payout_items:
            logger.info("D2D API returned no payout items for the requested period.")
            return []

        records: list[dict] = []
        for entry in payout_items:
            try:
                records.append(self._normalise_royalty_entry(entry, start_date, end_date))
            except (KeyError, ValueError, TypeError, InvalidOperation) as exc:
                logger.warning("Skipping unparseable D2D payout entry: %s", exc)

        logger.info(
            "Normalised %d royalty records from %d raw D2D payout items.",
            len(records),
            len(payout_items),
        )
        return records

    async def fetch_book_list(self) -> list[dict]:
        """Fetch the published book catalog from the D2D API.

        Returns a list of normalised book dicts with keys:
        ``title``, ``isbn``, ``author``, ``format``, ``status``, ``channels``.

        Raises:
            D2DError: On non-retriable HTTP errors or exhausted retries.
        """
        logger.info("Fetching D2D book catalog.")

        data = await self._request("GET", "/books")

        if isinstance(data, list):
            book_items = data
        else:
            book_items = data.get("books") or data.get("titles") or data.get("catalog") or []

        if not book_items:
            logger.info("D2D API returned an empty book catalog.")
            return []

        books: list[dict] = []
        for entry in book_items:
            try:
                books.append(self._normalise_book_entry(entry))
            except (KeyError, ValueError, TypeError) as exc:
                logger.warning("Skipping unparseable D2D book entry: %s", exc)

        logger.info(
            "Normalised %d books from %d raw D2D catalog items.",
            len(books),
            len(book_items),
        )
        return books


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def get_d2d_client() -> D2DClient | None:
    """Return a configured ``D2DClient`` if credentials are available.

    Reads the ``D2D_API_KEY`` and ``D2D_API_URL`` values from the environment
    (via ``app.config.get_settings`` is not used here because these values are
    read directly from ``os.environ``, matching the existing pattern in
    ``analytics.py``).  When the API key is missing or empty, ``None`` is
    returned and a warning is logged.

    Returns:
        A ready-to-use ``D2DClient``, or ``None`` if credentials are not set.
    """
    import os

    api_key = os.environ.get("D2D_API_KEY", "")
    if not api_key:
        logger.warning("D2D API key (D2D_API_KEY) not configured; " "D2DClient will not be available.")
        return None

    base_url = os.environ.get("D2D_API_URL", DEFAULT_BASE_URL)

    logger.info(
        "D2D API key found. Creating D2DClient (base_url=%s).",
        base_url,
    )
    return D2DClient(api_key=api_key, base_url=base_url)
