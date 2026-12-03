"""Royalty import: the one path from a distributor report to ``royalty_records``.

Every way royalty rows reach the database goes through this module: the
``POST /api/v1/royalties/import`` and ``POST /api/v1/analytics/royalties/import``
endpoints, the ``analytics.import_royalties`` Celery task, and the vendor API
sync in ``app/tasks/analytics.py``. (``csv_queue.py`` used to be a second,
diverging copy of the CSV parsers; it is gone.)

Parsing
-------
One header-alias table per distributor (Amazon KDP, IngramSpark,
Draft2Digital). The first alias present in the CSV header wins, so both the
long-standing column names and the ones in the sample reports under
``backend/tests/fixtures/royalty_imports/`` parse. A row with no title, or no
parseable reporting period, is skipped and reported -- it is never given
"this month" as a period, because the period is part of the row's identity.

Idempotency -- the natural key
------------------------------
A royalty row is identified, inside one organisation, by::

    platform | book reference | marketplace | format | period start | currency

* platform: canonical ``Platform`` value (``kdp``, ``ingram_spark``,
  ``draft2digital``).
* book reference: ``isbn:<digits>`` when the row has an ISBN, else
  ``asin:<ASIN>``, else ``title:<casefolded, whitespace-collapsed title>``.
* marketplace: the store / channel (``Amazon.com``, ``Apple Books``,
  ``Expanded Distribution``), casefolded.
* format: ``ebook``, ``kenp`` (Kindle Unlimited pages read), ``paperback``,
  ``hardcover``, ``audiobook``.
* period start: the UTC date the reporting period starts (``YYYY-MM-DD``):
  the first of the month for a monthly value (``2026-01``, ``January 2026``),
  the day itself for a dated row. Daily rows stay separate records.
* currency: ISO code, upper-cased. Two currencies never merge.

The SHA-256 of that string is stored in ``royalty_records.natural_key`` with a
unique constraint on ``(org_id, natural_key)`` (migration 032). Rows in one
file that share a key (KDP lists Standard and Countdown sales of the same
book separately, IngramSpark lists sales and returns separately) are summed
into one record. Importing a file upserts by that key: new keys are inserted,
changed amounts are overwritten with the file's values, identical rows are
not written at all -- so importing the same CSV twice changes nothing.
"""

from __future__ import annotations

import base64
import binascii
import csv
import hashlib
import io
import logging
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.analytics.models import RoyaltyRecord
from app.modules.analytics.schemas import Platform, RoyaltyImportResponse

logger = logging.getLogger(__name__)

# Bounds on what one import may carry. A month of KDP across every
# marketplace for a large catalogue is a few thousand rows.
MAX_IMPORT_BYTES = 10 * 1024 * 1024
MAX_IMPORT_ROWS = 100_000
# raw_data keeps the source rows of an aggregated record for audit; cap it.
_MAX_RAW_ROWS_PER_RECORD = 20

_CENTS = Decimal("0.01")
_RATE_PLACES = Decimal("0.0001")

SUPPORTED_PLATFORMS: tuple[Platform, ...] = (Platform.KDP, Platform.INGRAM_SPARK, Platform.DRAFT2DIGITAL)

# Aliases accepted wherever a platform is named: the analytics enum values,
# the publishing module's short keys, and common display names.
_PLATFORM_ALIASES: dict[str, Platform] = {
    "kdp": Platform.KDP,
    "amazon_kdp": Platform.KDP,
    "amazon": Platform.KDP,
    "kindle": Platform.KDP,
    "ingram_spark": Platform.INGRAM_SPARK,
    "ingramspark": Platform.INGRAM_SPARK,
    "ingram": Platform.INGRAM_SPARK,
    "draft2digital": Platform.DRAFT2DIGITAL,
    "d2d": Platform.DRAFT2DIGITAL,
}


class RoyaltyImportError(ValueError):
    """The upload as a whole cannot be imported (size, encoding, platform)."""


# Kept for callers that catch the old name.
RoyaltyParseError = RoyaltyImportError


def resolve_platform(value: str | Platform) -> Platform:
    """Map any accepted platform spelling to a supported ``Platform``."""
    if isinstance(value, Platform):
        if value in SUPPORTED_PLATFORMS:
            return value
        raise RoyaltyImportError(f"Unsupported platform: {value.value}")
    key = value.strip().lower().replace("-", "_").replace(" ", "_")
    resolved = _PLATFORM_ALIASES.get(key)
    if resolved is None:
        raise RoyaltyImportError(f"Unsupported platform: {value}")
    return resolved


# ---------------------------------------------------------------------------
# Header aliases (first match wins, case-insensitive)
# ---------------------------------------------------------------------------

_KDP_ALIASES: dict[str, list[str]] = {
    "title": ["Title", "Book Title", "ASIN Title"],
    "asin": ["ASIN"],
    "isbn": ["ISBN"],
    "marketplace": ["Marketplace", "Store"],
    "period": ["Royalty Date", "Royalty Period", "Date", "Reporting Period", "Period"],
    "units_sold": ["Units Sold", "Paid Units", "Units"],
    "units_refunded": ["Units Refunded", "Refunds"],
    "net_units": ["Net Units Sold", "Net Units"],
    "kenp": ["KENP Read", "Kindle Edition Normalized Page (KENP) Read", "KENP Pages", "Pages Read"],
    "list_price": ["Avg List Price", "Avg. List Price without tax", "Avg List Price without tax", "List Price"],
    "royalty": ["Royalty", "Royalty (USD)", "Earnings", "Net Royalty"],
    "rate": ["Royalty Rate", "Rate"],
    "royalty_type": ["Royalty Type"],
    "transaction_type": ["Transaction Type", "Type"],
    "format": ["Format"],
    "currency": ["Currency", "Currency Code"],
}

_INGRAM_ALIASES: dict[str, list[str]] = {
    "title": ["Title", "Book Title"],
    "isbn": ["ISBN", "ISBN13"],
    "marketplace": ["Sales Channel", "Channel", "Market"],
    "period": ["Reporting Month", "Reporting Date", "Month", "Transaction Date", "Sales Date"],
    "net_qty": ["Net Qty", "Net Quantity"],
    "quantity": ["Quantity", "Qty Sold", "Units Sold"],
    "sale_return": ["Sale/Return", "Transaction Type"],
    "royalty": ["Publisher Compensation", "Net Compensation", "Compensation", "Publisher Comp", "Amount"],
    "list_price": ["List Price", "Retail Price"],
    "format": ["Format", "Binding", "Product Type"],
    "currency": ["Currency Code", "Currency"],
}

_D2D_ALIASES: dict[str, list[str]] = {
    "title": ["Title", "Book", "Book Title"],
    "isbn": ["ISBN", "ISBN13"],
    "marketplace": ["Retailer", "Channel", "Vendor", "Store"],
    "period": ["Sale Date", "Period", "Month", "Reporting Month"],
    "units_sold": ["Units Sold", "Units", "Qty"],
    "royalty": ["Earnings", "Payout", "Author Earnings", "Net Earnings", "Royalty", "Amount"],
    "list_price": ["List Price", "Price"],
    "format": ["Format", "Product Type"],
    "currency": ["Currency"],
}

# Header signatures used to recognise a file when the platform is "auto".
_DETECT_SIGNATURES: list[tuple[Platform, set[str]]] = [
    (Platform.KDP, {"asin"}),
    (Platform.KDP, {"kenp read"}),
    (Platform.KDP, {"royalty date"}),
    (Platform.INGRAM_SPARK, {"publisher compensation"}),
    (Platform.INGRAM_SPARK, {"net qty"}),
    (Platform.DRAFT2DIGITAL, {"retailer"}),
    (Platform.DRAFT2DIGITAL, {"payout"}),
]


def detect_platform(csv_text: str) -> Platform | None:
    """Guess the distributor from the header row, or ``None`` if unsure."""
    first_line = csv_text.lstrip("﻿").splitlines()[0] if csv_text.strip() else ""
    headers = {h.strip().lower() for h in next(csv.reader([first_line]), [])}
    for platform, signature in _DETECT_SIGNATURES:
        if signature <= headers:
            return platform
    return None


# ---------------------------------------------------------------------------
# Value helpers
# ---------------------------------------------------------------------------

_CURRENCY_SYMBOLS = ("$", "£", "€", "¥")


def _safe_decimal(value: str | None, default: Decimal = Decimal("0.00")) -> Decimal:
    """Parse a money/number string: currency symbols, thousands commas, ``(1.00)``."""
    if value is None or not str(value).strip():
        return default
    cleaned = str(value).strip()
    for symbol in _CURRENCY_SYMBOLS:
        cleaned = cleaned.replace(symbol, "")
    cleaned = cleaned.replace(",", "").strip()
    if cleaned in ("-", "—"):
        return default
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1]
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return default


def _safe_int(value: str | None, default: int = 0) -> int:
    if value is None or not str(value).strip():
        return default
    try:
        return int(Decimal(str(value).strip().replace(",", "")))
    except (InvalidOperation, ValueError):
        return default


def _parse_rate(value: str | None) -> Decimal | None:
    """``70%`` / ``0.70`` / ``70`` -> ``0.7000``; blank -> ``None``."""
    if value is None or not str(value).strip():
        return None
    raw = str(value).strip().rstrip("%").strip()
    rate = _safe_decimal(raw, Decimal("-1"))
    if rate < 0:
        return None
    if rate > 1:
        rate = rate / Decimal("100")
    if rate > 1:
        return None
    return rate.quantize(_RATE_PLACES, rounding=ROUND_HALF_UP)


_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y-%m",
    "%m/%d/%Y",
    "%m/%d/%y",
    "%Y/%m/%d",
    "%m/%Y",
    "%Y-%m-%dT%H:%M:%S",
    "%B %Y",  # January 2024
    "%b %Y",  # Jan 2024
    "%d/%m/%Y",
)


def _parse_date(value: str | None, formats: Sequence[str] | None = None) -> datetime | None:
    """Parse a reporting date into an aware UTC datetime, or ``None``."""
    if value is None or not str(value).strip():
        return None
    cleaned = str(value).strip()[:40]
    for fmt in formats or _DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


_MONTH_FORMATS = frozenset({"%Y-%m", "%m/%Y", "%B %Y", "%b %Y"})


def _parse_period(value: str | None) -> tuple[datetime, datetime] | None:
    """``(start, exclusive end)`` of a reporting period.

    A month-only value (``2026-01``, ``January 2026``) covers the month; a
    full date covers that day. The start is kept as reported, never moved, so
    daily rows from one month stay distinct records.
    """
    if value is None or not str(value).strip():
        return None
    cleaned = str(value).strip()[:40]
    for fmt in _DATE_FORMATS:
        try:
            start = datetime.strptime(cleaned, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
        if fmt in _MONTH_FORMATS:
            return start, _month_end(start)
        return start, start + timedelta(days=1)
    return None


def _month_end(start: datetime) -> datetime:
    """First instant of the month after ``start`` (the exclusive period end)."""
    if start.month == 12:
        return start.replace(year=start.year + 1, month=1, day=1)
    return start.replace(month=start.month + 1, day=1)


def _infer_format(format_str: str | None) -> str:
    lower = (format_str or "").lower().strip()
    if "kenp" in lower or "kindle unlimited" in lower or "pages read" in lower or lower == "ku":
        return "kenp"
    if "kindle" in lower or "ebook" in lower or "digital" in lower:
        return "ebook"
    if "paperback" in lower or "print" in lower or "pod" in lower:
        return "paperback"
    if "hardcover" in lower or "hardback" in lower or "hard" in lower:
        return "hardcover"
    if "audio" in lower:
        return "audiobook"
    return "ebook"


def _normalise_isbn(value: str | None) -> str | None:
    if not value:
        return None
    digits = re.sub(r"[^0-9Xx]", "", value)[:20]
    return digits.upper() or None


def _normalise_title(value: str) -> str:
    return " ".join(value.split()).casefold()


def _pick(row: Mapping[str, Any], lowered: Mapping[str, str], aliases: Iterable[str]) -> str | None:
    """First non-empty value among ``aliases`` (header match is case-insensitive)."""
    for alias in aliases:
        key = lowered.get(alias.lower())
        if key is None:
            continue
        value = row.get(key)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return None


def decode_file_content(content: str) -> str:
    """Return CSV text from either base64 or plain text.

    Base64 is tried strictly (``validate=True`` after stripping whitespace), so
    a plain CSV -- which always contains commas, never base64 -- is returned
    as it is instead of being half-decoded into garbage.
    """
    compact = "".join(content.split())
    if compact:
        try:
            decoded = base64.b64decode(compact, validate=True)
            return decoded.decode("utf-8-sig")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            logger.debug("royalty import content is not base64; treating it as plain text")
    return content.lstrip("﻿")


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


@dataclass
class ParseResult:
    records: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    rows_read: int = 0


def _base_record(
    platform: Platform,
    *,
    title: str,
    marketplace: str,
    format_type: str,
    period: tuple[datetime, datetime],
    currency: str,
    asin: str | None = None,
    isbn: str | None = None,
    units_sold: int = 0,
    units_refunded: int = 0,
    net_units: int | None = None,
    list_price: Decimal = Decimal("0.00"),
    royalty_rate: Decimal | None = None,
    gross_revenue: Decimal | None = None,
    net_revenue: Decimal = Decimal("0.00"),
    raw: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if net_units is None:
        net_units = units_sold - units_refunded
    if gross_revenue is None:
        gross_revenue = list_price * net_units if list_price and net_units else net_revenue
    return {
        "platform": platform.value,
        "marketplace": (marketplace or "Unknown")[:100],
        "title": title[:500],
        "asin": (asin or None) and asin.upper()[:50],
        "isbn": _normalise_isbn(isbn),
        "format_type": format_type,
        "units_sold": units_sold,
        "units_refunded": units_refunded,
        "net_units": net_units,
        "list_price": list_price.quantize(_CENTS, rounding=ROUND_HALF_UP),
        "royalty_rate": royalty_rate if royalty_rate is not None else Decimal("0.0000"),
        "gross_revenue": gross_revenue.quantize(_CENTS, rounding=ROUND_HALF_UP),
        "net_revenue": net_revenue.quantize(_CENTS, rounding=ROUND_HALF_UP),
        "currency": (currency or "USD").strip().upper()[:3] or "USD",
        "period_start": period[0],
        "period_end": period[1],
        "raw_data": dict(raw) if raw is not None else None,
    }


def _parse_kdp_row(row: Mapping[str, Any], lowered: Mapping[str, str]) -> dict[str, Any]:
    a = _KDP_ALIASES
    units_sold = _safe_int(_pick(row, lowered, a["units_sold"]))
    units_refunded = _safe_int(_pick(row, lowered, a["units_refunded"]))
    net_raw = _pick(row, lowered, a["net_units"])
    net_units = _safe_int(net_raw) if net_raw is not None else None
    if net_units == 0 and (units_sold or units_refunded):
        net_units = units_sold - units_refunded
    kenp = _safe_int(_pick(row, lowered, a["kenp"]))
    type_text = " ".join(
        t
        for t in (
            _pick(row, lowered, a["format"]),
            _pick(row, lowered, a["transaction_type"]),
            _pick(row, lowered, a["royalty_type"]),
        )
        if t
    )
    format_type = _infer_format(type_text)
    if kenp and not units_sold:
        format_type = "kenp"
    period = _parse_period(_pick(row, lowered, a["period"]))
    assert period is not None  # checked by the caller
    return _base_record(
        Platform.KDP,
        title=_pick(row, lowered, a["title"]) or "",
        marketplace=_pick(row, lowered, a["marketplace"]) or "Amazon.com",
        format_type=format_type,
        period=period,
        currency=_pick(row, lowered, a["currency"]) or "USD",
        asin=_pick(row, lowered, a["asin"]),
        isbn=_pick(row, lowered, a["isbn"]),
        units_sold=units_sold,
        units_refunded=units_refunded,
        net_units=net_units,
        list_price=_safe_decimal(_pick(row, lowered, a["list_price"])),
        royalty_rate=_parse_rate(_pick(row, lowered, a["rate"])),
        net_revenue=_safe_decimal(_pick(row, lowered, a["royalty"])),
        raw=row,
    )


def _parse_ingram_row(row: Mapping[str, Any], lowered: Mapping[str, str]) -> dict[str, Any]:
    a = _INGRAM_ALIASES
    net_qty_raw = _pick(row, lowered, a["net_qty"])
    if net_qty_raw is not None:
        net_qty = _safe_int(net_qty_raw)
        units_sold, units_refunded = (net_qty, 0) if net_qty >= 0 else (0, -net_qty)
    else:
        quantity = _safe_int(_pick(row, lowered, a["quantity"]))
        sale_type = (_pick(row, lowered, a["sale_return"]) or "Sale").lower()
        if sale_type == "return":
            units_sold, units_refunded = 0, abs(quantity)
        else:
            units_sold, units_refunded = quantity, 0
    period = _parse_period(_pick(row, lowered, a["period"]))
    assert period is not None  # checked by the caller
    compensation = _safe_decimal(_pick(row, lowered, a["royalty"]))
    return _base_record(
        Platform.INGRAM_SPARK,
        title=_pick(row, lowered, a["title"]) or "",
        marketplace=_pick(row, lowered, a["marketplace"]) or "IngramSpark",
        format_type=_infer_format(_pick(row, lowered, a["format"]) or "print"),
        period=period,
        currency=_pick(row, lowered, a["currency"]) or "USD",
        isbn=_pick(row, lowered, a["isbn"]),
        units_sold=units_sold,
        units_refunded=units_refunded,
        list_price=_safe_decimal(_pick(row, lowered, a["list_price"])),
        gross_revenue=compensation,
        net_revenue=compensation,
        raw=row,
    )


def _parse_d2d_row(row: Mapping[str, Any], lowered: Mapping[str, str]) -> dict[str, Any]:
    a = _D2D_ALIASES
    units = _safe_int(_pick(row, lowered, a["units_sold"]))
    period = _parse_period(_pick(row, lowered, a["period"]))
    assert period is not None  # checked by the caller
    payout = _safe_decimal(_pick(row, lowered, a["royalty"]))
    return _base_record(
        Platform.DRAFT2DIGITAL,
        title=_pick(row, lowered, a["title"]) or "",
        marketplace=_pick(row, lowered, a["marketplace"]) or "Draft2Digital",
        format_type=_infer_format(_pick(row, lowered, a["format"]) or "ebook"),
        period=period,
        currency=_pick(row, lowered, a["currency"]) or "USD",
        isbn=_pick(row, lowered, a["isbn"]),
        units_sold=units,
        list_price=_safe_decimal(_pick(row, lowered, a["list_price"])),
        gross_revenue=payout,
        net_revenue=payout,
        raw=row,
    )


_ROW_PARSERS = {
    Platform.KDP: (_KDP_ALIASES, _parse_kdp_row),
    Platform.INGRAM_SPARK: (_INGRAM_ALIASES, _parse_ingram_row),
    Platform.DRAFT2DIGITAL: (_D2D_ALIASES, _parse_d2d_row),
}


def parse_royalty_csv(platform: Platform, csv_text: str) -> ParseResult:
    """Parse one distributor CSV into normalised record dicts (not yet merged)."""
    platform = resolve_platform(platform)
    aliases, row_parser = _ROW_PARSERS[platform]
    result = ParseResult()
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("﻿")))
    lowered = {(h or "").strip().lower(): h for h in (reader.fieldnames or []) if h}
    for row_number, row in enumerate(reader, start=2):
        if result.rows_read >= MAX_IMPORT_ROWS:
            result.errors.append(f"File has more than {MAX_IMPORT_ROWS} rows; the rest were not read")
            break
        result.rows_read += 1
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            result.rows_read -= 1
            continue
        title = _pick(row, lowered, aliases["title"])
        if not title:
            result.errors.append(f"Row {row_number}: missing title, skipped")
            continue
        period_raw = _pick(row, lowered, aliases["period"])
        if _parse_period(period_raw) is None:
            result.errors.append(
                f"Row {row_number}: missing or unreadable reporting period ({(period_raw or '')[:40]!r}), skipped"
            )
            continue
        try:
            result.records.append(row_parser(row, lowered))
        except (KeyError, ValueError, TypeError, InvalidOperation, AttributeError) as exc:
            logger.warning("%s royalty row %d parse error: %s", platform.value, row_number, exc)
            result.errors.append(f"Row {row_number}: {exc}")
    return result


def parse_kdp_csv(csv_text: str) -> list[dict[str, Any]]:
    return parse_royalty_csv(Platform.KDP, csv_text).records


def parse_ingram_spark_csv(csv_text: str) -> list[dict[str, Any]]:
    return parse_royalty_csv(Platform.INGRAM_SPARK, csv_text).records


def parse_d2d_csv(csv_text: str) -> list[dict[str, Any]]:
    return parse_royalty_csv(Platform.DRAFT2DIGITAL, csv_text).records


# ---------------------------------------------------------------------------
# Natural key and merging
# ---------------------------------------------------------------------------


def book_reference(record: Mapping[str, Any]) -> str:
    """The book part of the natural key (see module docstring)."""
    isbn = _normalise_isbn(record.get("isbn"))
    if isbn:
        return f"isbn:{isbn}"
    asin = (record.get("asin") or "").strip().upper()
    if asin:
        return f"asin:{asin}"
    return f"title:{_normalise_title(record.get('title') or '')}"


def _period_date(value: datetime | date) -> date:
    return value.date() if isinstance(value, datetime) else value


def natural_key(record: Mapping[str, Any]) -> str:
    parts = (
        str(record["platform"]),
        book_reference(record),
        str(record.get("marketplace") or "").strip().casefold(),
        str(record.get("format_type") or "ebook"),
        _period_date(record["period_start"]).isoformat(),
        str(record.get("currency") or "USD").strip().upper(),
    )
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


_SUMMED_FIELDS = ("units_sold", "units_refunded", "net_units", "gross_revenue", "net_revenue")


def merge_records(records: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Group records by natural key, summing quantities and money."""
    merged: dict[str, dict[str, Any]] = {}
    for record in records:
        key = natural_key(record)
        existing = merged.get(key)
        raw = record.get("raw_data")
        if existing is None:
            entry = dict(record)
            entry["raw_data"] = {"rows": [raw] if raw is not None else []}
            merged[key] = entry
            continue
        for name in _SUMMED_FIELDS:
            existing[name] = existing[name] + record[name]
        if record.get("list_price") and not existing.get("list_price"):
            existing["list_price"] = record["list_price"]
        rows = existing["raw_data"]["rows"]
        if raw is not None and len(rows) < _MAX_RAW_ROWS_PER_RECORD:
            rows.append(raw)
    return merged


# ---------------------------------------------------------------------------
# Upsert
# ---------------------------------------------------------------------------


@dataclass
class UpsertResult:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    record_ids: list[uuid.UUID] = field(default_factory=list)


_COMPARED_FIELDS = (
    "title",
    "asin",
    "isbn",
    "book_id",
    "units_sold",
    "units_refunded",
    "net_units",
    "list_price",
    "royalty_rate",
    "gross_revenue",
    "net_revenue",
)


def _same(existing: RoyaltyRecord, values: Mapping[str, Any]) -> bool:
    if existing.deleted_at is not None:
        return False
    for name in _COMPARED_FIELDS:
        current = getattr(existing, name)
        new = values.get(name)
        if isinstance(new, Decimal) or isinstance(current, Decimal):
            if Decimal(str(current or 0)) != Decimal(str(new or 0)):
                return False
        elif current != new:
            return False
    return True


async def _book_index(db: AsyncSession, org_id: uuid.UUID) -> dict[str, uuid.UUID]:
    """Map isbn:/asin:/title: references to this org's book ids."""
    from app.models.project import Book, Project

    rows = (
        await db.execute(
            select(Book.id, Book.isbn, Book.asin, Book.title)
            .join(Project, Project.id == Book.project_id)
            .where(Project.org_id == org_id, Book.deleted_at.is_(None))
        )
    ).all()
    index: dict[str, uuid.UUID] = {}
    title_counts: dict[str, int] = {}
    for _book_id, _isbn, _asin, title in rows:
        ref = f"title:{_normalise_title(title or '')}"
        title_counts[ref] = title_counts.get(ref, 0) + 1
    for book_id, isbn, asin, title in rows:
        if isbn and _normalise_isbn(isbn):
            index[f"isbn:{_normalise_isbn(isbn)}"] = book_id
        if asin:
            index[f"asin:{asin.strip().upper()}"] = book_id
        ref = f"title:{_normalise_title(title or '')}"
        if title_counts.get(ref) == 1:  # an ambiguous title links nothing
            index[ref] = book_id
    return index


def _link_book(record: Mapping[str, Any], index: Mapping[str, uuid.UUID]) -> uuid.UUID | None:
    for ref in (
        f"isbn:{_normalise_isbn(record.get('isbn'))}" if record.get("isbn") else None,
        f"asin:{(record.get('asin') or '').strip().upper()}" if record.get("asin") else None,
        f"title:{_normalise_title(record.get('title') or '')}",
    ):
        if ref and ref in index:
            return index[ref]
    return None


async def upsert_royalty_records(
    db: AsyncSession,
    org_id: uuid.UUID,
    records: Iterable[Mapping[str, Any]],
    *,
    batch_id: uuid.UUID,
) -> UpsertResult:
    """Merge ``records`` by natural key and upsert them for ``org_id``."""
    merged = merge_records(records)
    result = UpsertResult()
    if not merged:
        return result

    index = await _book_index(db, org_id)
    for values in merged.values():
        values["book_id"] = values.get("book_id") or _link_book(values, index)

    keys = list(merged)
    existing: dict[str, RoyaltyRecord] = {}
    for start in range(0, len(keys), 500):
        chunk = keys[start : start + 500]
        rows = (
            await db.execute(
                select(RoyaltyRecord).where(RoyaltyRecord.org_id == org_id, RoyaltyRecord.natural_key.in_(chunk))
            )
        ).scalars()
        for found in rows:
            if found.natural_key:
                existing[found.natural_key] = found

    for key, values in merged.items():
        current = existing.get(key)
        if current is not None and _same(current, values):
            result.unchanged += 1
            result.record_ids.append(current.id)
            continue
        if current is None:
            row = RoyaltyRecord(org_id=org_id, natural_key=key)
            db.add(row)
            result.created += 1
        else:
            row = current
            result.updated += 1
        for name in (
            "platform",
            "marketplace",
            "title",
            "asin",
            "isbn",
            "book_id",
            "format_type",
            "units_sold",
            "units_refunded",
            "net_units",
            "list_price",
            "royalty_rate",
            "gross_revenue",
            "net_revenue",
            "currency",
            "period_start",
            "period_end",
            "raw_data",
        ):
            setattr(row, name, values.get(name))
        # Legacy duplicate columns some readers still use.
        row.revenue = values["gross_revenue"]
        row.royalty = values["net_revenue"]
        row.import_batch_id = batch_id
        row.deleted_at = None
        if row.id is None:
            row.id = uuid.uuid4()
        result.record_ids.append(row.id)

    if result.created or result.updated:
        await db.flush()
    return result


# ---------------------------------------------------------------------------
# The import entry point
# ---------------------------------------------------------------------------


async def import_royalties(
    db: AsyncSession,
    org_id: uuid.UUID,
    platform: Platform | str,
    csv_content: str | bytes,
    *,
    actor_user_id: uuid.UUID | str | None = None,
    file_name: str | None = None,
    source: str = "csv",
) -> RoyaltyImportResponse:
    """Parse, merge and upsert one distributor report for ``org_id``.

    ``platform`` may be ``"auto"`` to detect the distributor from the header.
    Records an audit row (``royalties.import``) and emits
    ``royalties.import.completed`` in the caller's transaction whenever at
    least one row parsed (a file with no importable row writes nothing and
    returns its row errors).
    """
    if isinstance(csv_content, bytes):
        if len(csv_content) > MAX_IMPORT_BYTES:
            raise RoyaltyImportError(f"File is larger than {MAX_IMPORT_BYTES // (1024 * 1024)} MB")
        text_content = csv_content.decode("utf-8-sig", errors="replace")
    else:
        if len(csv_content) > MAX_IMPORT_BYTES * 2:  # base64 is ~4/3 the size
            raise RoyaltyImportError(f"File is larger than {MAX_IMPORT_BYTES // (1024 * 1024)} MB")
        text_content = decode_file_content(csv_content)
    if len(text_content.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise RoyaltyImportError(f"File is larger than {MAX_IMPORT_BYTES // (1024 * 1024)} MB")

    if isinstance(platform, str) and platform.strip().lower() == "auto":
        detected = detect_platform(text_content)
        if detected is None:
            raise RoyaltyImportError(
                "Could not recognise the report format from its header row; choose the platform explicitly"
            )
        resolved = detected
    else:
        resolved = resolve_platform(platform)

    parsed = parse_royalty_csv(resolved, text_content)
    batch_id = uuid.uuid4()
    if not parsed.records:
        errors = parsed.errors or ["No valid records found in file"]
        if parsed.errors:
            errors = [*parsed.errors, "No valid records found in file"]
        return RoyaltyImportResponse(
            import_batch_id=batch_id,
            records_imported=0,
            records_skipped=len(parsed.errors),
            errors=errors[:100],
            platform=resolved.value,
            rows_read=parsed.rows_read,
        )

    return await import_normalised_records(
        db,
        org_id,
        resolved,
        parsed.records,
        source=source,
        actor_user_id=actor_user_id,
        file_name=file_name,
        batch_id=batch_id,
        rows_read=parsed.rows_read,
        errors=parsed.errors,
    )


async def import_normalised_records(
    db: AsyncSession,
    org_id: uuid.UUID,
    platform: Platform | str,
    records: Sequence[Mapping[str, Any]],
    *,
    source: str,
    actor_user_id: uuid.UUID | str | None = None,
    file_name: str | None = None,
    batch_id: uuid.UUID | None = None,
    rows_read: int | None = None,
    errors: Sequence[str] = (),
) -> RoyaltyImportResponse:
    """Upsert already-normalised records, then audit and emit the event.

    Shared by the CSV import and the vendor API sync, so every source of
    royalty rows gets the same natural-key upsert, audit row and event.
    """
    resolved = resolve_platform(platform)
    batch_id = batch_id or uuid.uuid4()
    upserted = await upsert_royalty_records(db, org_id, records, batch_id=batch_id)
    rows = rows_read if rows_read is not None else len(records)

    summary = {
        "import_batch_id": str(batch_id),
        "platform": resolved.value,
        "source": source,
        "rows_read": rows,
        "records_created": upserted.created,
        "records_updated": upserted.updated,
        "records_unchanged": upserted.unchanged,
        "rows_skipped": len(errors),
    }
    from app.core.audit import record_audit
    from app.core.events import emit_event

    await record_audit(
        db,
        actor_user_id=actor_user_id,
        org_id=org_id,
        action="royalties.import",
        target_type="royalty_import",
        target_id=batch_id,
        metadata={**summary, "file_name": (file_name or "")[:200]},
    )
    await emit_event(db, org_id, "royalties.import.completed", summary)

    logger.info(
        "Royalty import for org %s (%s, %s): %d created, %d updated, %d unchanged, %d skipped",
        org_id,
        resolved.value,
        source,
        upserted.created,
        upserted.updated,
        upserted.unchanged,
        len(errors),
    )
    return RoyaltyImportResponse(
        import_batch_id=batch_id,
        records_imported=upserted.created + upserted.updated,
        records_skipped=len(errors),
        errors=list(errors)[:100],
        platform=resolved.value,
        rows_read=rows,
        records_created=upserted.created,
        records_updated=upserted.updated,
        records_unchanged=upserted.unchanged,
    )


__all__ = [
    "MAX_IMPORT_BYTES",
    "SUPPORTED_PLATFORMS",
    "ParseResult",
    "RoyaltyImportError",
    "RoyaltyParseError",
    "UpsertResult",
    "book_reference",
    "decode_file_content",
    "detect_platform",
    "import_normalised_records",
    "import_royalties",
    "merge_records",
    "natural_key",
    "parse_d2d_csv",
    "parse_ingram_spark_csv",
    "parse_kdp_csv",
    "parse_royalty_csv",
    "resolve_platform",
    "upsert_royalty_records",
]
