"""Proof-order business logic: create, quote, submit, cancel, poll.

Every function takes an explicit ``org_id`` (or an order already loaded for
one) and filters by it, on top of the tenant guard. Status changes go through
``_transition``, which validates against ``states.ALLOWED_TRANSITIONS``,
timestamps the change, appends a status-history row and emits
``proof_order.status_changed``. The shipping address never leaves the order
row: not into history, events, audit metadata or logs.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.events import emit_event
from app.core.exceptions import AppException, ConflictError, NotFoundError
from app.models.project import Book, Project
from app.modules.proof_orders.models import ProofOrder, ProofOrderStatusEvent
from app.modules.proof_orders.schemas import (
    PrintExportOut,
    ProofOrderCreate,
    ProofOrderDetail,
    ProofOrderSubmit,
    ProofOrderSummary,
    QuoteOut,
    StatusEventOut,
)
from app.modules.proof_orders.states import (
    CANCELLABLE,
    POLLABLE,
    TIMESTAMP_COLUMN,
    IllegalTransitionError,
    ProofOrderStatus,
    assert_transition,
    forward_steps,
)
from app.modules.proof_orders.vendors import (
    PrintSpec,
    ProofVendor,
    ShippingAddress,
    VendorError,
    VendorNotConfiguredError,
    VendorStatus,
    get_vendor,
)
from app.modules.publishing_ops.models import ExportJob

logger = logging.getLogger(__name__)

S = ProofOrderStatus

# A quote is honoured for this long; after that the user must re-quote.
QUOTE_TTL = timedelta(hours=24)
# Orders polled per sweep (the beat runs every 15 minutes).
POLL_BATCH = 200
# The export format and status that count as print-ready.
PRINT_EXPORT_FORMAT = "pdf"
PRINT_EXPORT_STATUS = "completed"


# ---------------------------------------------------------------------------
# Errors (rendered as the standard error envelope)
# ---------------------------------------------------------------------------


class VendorUnavailableError(AppException):
    def __init__(self, message: str) -> None:
        super().__init__(status_code=503, code="PROOF_VENDOR_NOT_CONFIGURED", message=message)


class PrintExportRequiredError(AppException):
    def __init__(self, message: str) -> None:
        super().__init__(status_code=422, code="PRINT_EXPORT_REQUIRED", message=message)


class VendorRequestError(AppException):
    def __init__(self, message: str) -> None:
        super().__init__(status_code=502, code="PROOF_VENDOR_ERROR", message=message)


class IllegalTransitionConflict(AppException):
    def __init__(self, message: str) -> None:
        super().__init__(status_code=409, code="ILLEGAL_TRANSITION", message=message)


def require_vendor() -> ProofVendor:
    try:
        return get_vendor()
    except VendorNotConfiguredError as exc:
        raise VendorUnavailableError(str(exc)) from exc


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes for timezone=True columns; they are UTC."""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


# ---------------------------------------------------------------------------
# Transitions
# ---------------------------------------------------------------------------


async def _transition(
    db: AsyncSession,
    order: ProofOrder,
    target: ProofOrderStatus,
    *,
    source: str,
    detail: str | None = None,
    at: datetime | None = None,
) -> None:
    current = ProofOrderStatus(order.status)
    assert_transition(current, target)
    when = at or _now()
    order.status = target.value
    column = TIMESTAMP_COLUMN.get(target)
    if column:
        setattr(order, column, when)
    if target == S.FAILED:
        order.failure_reason = (detail or "The vendor reported a failure without a reason.")[:2000]
    db.add(
        ProofOrderStatusEvent(
            org_id=order.org_id,
            proof_order_id=order.id,
            from_status=current.value,
            to_status=target.value,
            occurred_at=when,
            source=source,
            detail=detail[:2000] if detail else None,
        )
    )
    await emit_event(
        db,
        order.org_id,
        "proof_order.status_changed",
        {
            "proof_order_id": str(order.id),
            "book_id": str(order.book_id),
            "vendor": order.vendor,
            "from_status": current.value,
            "to_status": target.value,
            "source": source,
            "occurred_at": when.isoformat(),
        },
    )


async def apply_vendor_status(db: AsyncSession, order: ProofOrder, vs: VendorStatus) -> str:
    """Bring ``order`` in line with what the vendor reports.

    Returns ``"unchanged"``, ``"advanced"`` or ``"refused"`` (the vendor
    reported a transition our state machine does not allow, e.g. backwards;
    the order keeps its status and the raw vendor status is recorded).
    """
    order.vendor_status = vs.vendor_status
    order.last_polled_at = _now()
    if vs.tracking_url:
        order.tracking_url = vs.tracking_url
    if vs.status is None or vs.status.value == order.status:
        return "unchanged"
    try:
        steps = forward_steps(order.status, vs.status)
    except IllegalTransitionError:
        logger.warning(
            "proof order %s: vendor reported %s (%s) while order is %s; transition refused",
            order.id,
            vs.vendor_status,
            vs.status.value,
            order.status,
        )
        return "refused"
    for i, step in enumerate(steps):
        last = i == len(steps) - 1
        if last:
            detail = vs.detail or f"{order.vendor} reported {vs.vendor_status}."
            if step == S.FAILED and not vs.detail:
                detail = f"{order.vendor} reported {vs.vendor_status} without a reason."
        else:
            detail = f"Inferred: {order.vendor} reported {vs.vendor_status}, which passes through this state."
        await _transition(db, order, step, source="vendor", detail=detail)
    return "advanced"


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


async def _book_in_org(db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID) -> Book | None:
    stmt = (
        select(Book)
        .join(Project, Book.project_id == Project.id)
        .where(Book.id == book_id, Project.org_id == org_id, Book.deleted_at.is_(None))
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def get_order(db: AsyncSession, org_id: uuid.UUID, order_id: uuid.UUID) -> ProofOrder:
    stmt = select(ProofOrder).where(
        ProofOrder.id == order_id, ProofOrder.org_id == org_id, ProofOrder.deleted_at.is_(None)
    )
    order = (await db.execute(stmt)).scalar_one_or_none()
    if order is None:
        raise NotFoundError("Proof order")
    return order


def _quote_out(order: ProofOrder) -> QuoteOut | None:
    quoted_at = _aware(order.quoted_at)
    if quoted_at is None or order.quote_total is None or order.quote_currency is None:
        return None
    return QuoteOut(
        currency=order.quote_currency,
        subtotal=order.quote_subtotal or Decimal("0"),
        shipping=order.quote_shipping or Decimal("0"),
        tax=order.quote_tax or Decimal("0"),
        total=order.quote_total,
        quoted_at=quoted_at,
        expires_at=quoted_at + QUOTE_TTL,
    )


def _summary_fields(order: ProofOrder, book_title: str | None) -> dict[str, Any]:
    return {
        "id": order.id,
        "book_id": order.book_id,
        "book_title": book_title,
        "export_job_id": order.export_job_id,
        "vendor": order.vendor,
        "status": order.status,
        "quantity": order.quantity,
        "shipping_level": order.shipping_level,
        "quote": _quote_out(order),
        "vendor_order_id": order.vendor_order_id,
        "failure_reason": order.failure_reason,
        "created_at": order.created_at,
        "updated_at": order.updated_at,
    }


async def to_detail(db: AsyncSession, order: ProofOrder) -> ProofOrderDetail:
    await db.flush()
    await db.refresh(order)
    title = (await db.execute(select(Book.title).where(Book.id == order.book_id))).scalar_one_or_none()
    events = (
        (
            await db.execute(
                select(ProofOrderStatusEvent)
                .where(ProofOrderStatusEvent.proof_order_id == order.id, ProofOrderStatusEvent.org_id == order.org_id)
                .order_by(ProofOrderStatusEvent.occurred_at, ProofOrderStatusEvent.created_at)
            )
        )
        .scalars()
        .all()
    )
    return ProofOrderDetail(
        **_summary_fields(order, title),
        vendor_status=order.vendor_status,
        tracking_url=order.tracking_url,
        product_code=order.product_code,
        page_count=order.page_count,
        cover_url=order.cover_url,
        shipping_address=dict(order.shipping_address or {}),
        last_polled_at=order.last_polled_at,
        submitted_at=order.submitted_at,
        in_production_at=order.in_production_at,
        shipped_at=order.shipped_at,
        delivered_at=order.delivered_at,
        cancelled_at=order.cancelled_at,
        failed_at=order.failed_at,
        can_cancel=ProofOrderStatus(order.status) in CANCELLABLE,
        history=[StatusEventOut.model_validate(e) for e in events],
    )


async def list_orders(db: AsyncSession, org_id: uuid.UUID, *, limit: int = 100) -> list[ProofOrderSummary]:
    stmt = (
        select(ProofOrder, Book.title)
        .outerjoin(Book, Book.id == ProofOrder.book_id)
        .where(ProofOrder.org_id == org_id, ProofOrder.deleted_at.is_(None))
        .order_by(ProofOrder.created_at.desc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    return [ProofOrderSummary(**_summary_fields(order, title)) for order, title in rows]


async def list_print_exports(
    db: AsyncSession, org_id: uuid.UUID, *, book_id: uuid.UUID | None = None
) -> list[PrintExportOut]:
    stmt = (
        select(ExportJob, Book.title)
        .join(Book, Book.id == ExportJob.book_id)
        .where(
            ExportJob.org_id == org_id,
            ExportJob.format == PRINT_EXPORT_FORMAT,
            ExportJob.status == PRINT_EXPORT_STATUS,
            ExportJob.file_url.is_not(None),
            ExportJob.deleted_at.is_(None),
        )
        .order_by(ExportJob.created_at.desc())
        .limit(100)
    )
    if book_id is not None:
        stmt = stmt.where(ExportJob.book_id == book_id)
    rows = (await db.execute(stmt)).all()
    return [
        PrintExportOut(
            export_job_id=job.id,
            book_id=job.book_id,
            book_title=title,
            page_count=job.page_count,
            created_at=job.created_at,
        )
        for job, title in rows
    ]


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


async def create_order(
    db: AsyncSession,
    org_id: uuid.UUID,
    user_id: uuid.UUID | None,
    data: ProofOrderCreate,
    vendor: ProofVendor,
) -> ProofOrder:
    book = await _book_in_org(db, org_id, data.book_id)
    if book is None:
        raise NotFoundError("Book")

    export = (
        await db.execute(
            select(ExportJob).where(
                ExportJob.id == data.export_job_id,
                ExportJob.org_id == org_id,
                ExportJob.book_id == book.id,
                ExportJob.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if export is None:
        has_any = await list_print_exports(db, org_id, book_id=book.id)
        if not has_any:
            raise PrintExportRequiredError(
                f"'{book.title}' has no completed print-ready PDF export. "
                "Run a PDF export from Publishing first, then order a proof from it."
            )
        raise NotFoundError("Export", "That export does not exist for this book.")
    if export.format != PRINT_EXPORT_FORMAT or export.status != PRINT_EXPORT_STATUS or not export.file_url:
        raise PrintExportRequiredError(
            f"A proof prints from a completed print-ready PDF export; this export is "
            f"{export.format} and {export.status}. Choose a completed PDF export."
        )
    if not export.page_count:
        raise PrintExportRequiredError(
            "This PDF export has no page count, which the printer needs to price and print it. Re-run the PDF export."
        )

    order = ProofOrder(
        id=uuid.uuid4(),
        org_id=org_id,
        book_id=book.id,
        export_job_id=export.id,
        created_by=user_id,
        vendor=vendor.name,
        status=S.DRAFT.value,
        quantity=data.quantity,
        shipping_level=data.shipping_level,
        product_code=data.product_code,
        page_count=export.page_count,
        interior_url=export.file_url,
        cover_url=str(data.cover_url),
        shipping_address=data.shipping_address.model_dump(),
    )
    db.add(order)
    await db.flush()
    created = _now()
    db.add(
        ProofOrderStatusEvent(
            org_id=org_id,
            proof_order_id=order.id,
            from_status=None,
            to_status=S.DRAFT.value,
            occurred_at=created,
            source="user",
            detail="Order created.",
        )
    )
    await db.flush()
    return order


def _spec(order: ProofOrder, title: str) -> PrintSpec:
    return PrintSpec(
        external_id=str(order.id),
        title=title,
        page_count=order.page_count,
        quantity=order.quantity,
        interior_url=order.interior_url,
        cover_url=order.cover_url,
        product_code=order.product_code,
    )


def _address(order: ProofOrder) -> ShippingAddress:
    a = order.shipping_address or {}
    return ShippingAddress(
        name=a["name"],
        street1=a["street1"],
        street2=a.get("street2"),
        city=a["city"],
        state_code=a.get("state_code"),
        postcode=a["postcode"],
        country_code=a["country_code"],
        phone_number=a["phone_number"],
        email=a["email"],
    )


async def _title(db: AsyncSession, order: ProofOrder) -> str:
    title = (await db.execute(select(Book.title).where(Book.id == order.book_id))).scalar_one_or_none()
    return title or "Proof copy"


def _require_status(order: ProofOrder, allowed: set[ProofOrderStatus], action: str) -> None:
    if ProofOrderStatus(order.status) not in allowed:
        raise IllegalTransitionConflict(f"Cannot {action} a proof order that is {order.status}.")


def _require_same_vendor(order: ProofOrder, vendor: ProofVendor) -> None:
    if order.vendor != vendor.name:
        raise VendorUnavailableError(
            f"This order was placed with {order.vendor}, but the configured print vendor is {vendor.name}."
        )


async def quote_order(db: AsyncSession, order: ProofOrder, vendor: ProofVendor) -> ProofOrder:
    _require_status(order, {S.DRAFT}, "quote")
    _require_same_vendor(order, vendor)
    try:
        quote = await vendor.quote(_spec(order, await _title(db, order)), _address(order), order.shipping_level)
    except VendorError as exc:
        raise VendorRequestError(f"The print vendor could not quote this order: {exc.message}") from exc
    order.quote_currency = quote.currency
    order.quote_subtotal = quote.subtotal
    order.quote_shipping = quote.shipping
    order.quote_tax = quote.tax
    order.quote_total = quote.total
    order.quoted_at = _now()
    await db.flush()
    return order


async def submit_order(
    db: AsyncSession,
    order: ProofOrder,
    vendor: ProofVendor,
    confirm: ProofOrderSubmit,
    *,
    actor_user_id: uuid.UUID | str | None,
    ip: str | None = None,
) -> ProofOrder:
    """Send the order to the vendor.

    Refusals before the vendor is called (wrong state, no/expired/mismatched
    quote, unreachable interior file) raise and change nothing. A vendor error
    once the order has been sent moves it to ``failed`` with the reason, and
    is returned (not raised) so the failure is committed and shown.
    """
    _require_status(order, {S.DRAFT}, "submit")
    _require_same_vendor(order, vendor)
    quoted_at = _aware(order.quoted_at)
    if quoted_at is None or order.quote_total is None:
        raise ConflictError("Get a quote before submitting, so you see the price first.")
    if _now() - quoted_at > QUOTE_TTL:
        raise ConflictError("The quote has expired. Get a new quote before submitting.")
    if confirm.currency.upper() != order.quote_currency or confirm.confirm_total != order.quote_total:
        raise ConflictError(
            f"The confirmed total {confirm.confirm_total} {confirm.currency.upper()} does not match the "
            f"quote of {order.quote_total} {order.quote_currency}. Review the quote and confirm again."
        )
    if not order.interior_url.startswith("https://"):
        raise PrintExportRequiredError(
            "The PDF export is not stored at an https URL the printer can fetch, so it cannot be printed."
        )

    audit_meta: dict[str, Any] = {
        "vendor": order.vendor,
        "quantity": order.quantity,
        "quote_total": str(order.quote_total),
        "currency": order.quote_currency,
    }
    try:
        submission = await vendor.submit(_spec(order, await _title(db, order)), _address(order), order.shipping_level)
    except VendorError as exc:
        reason = f"The print vendor rejected the order: {exc.message}"
        if exc.retryable:
            reason = (
                f"The print vendor could not be reached or failed while accepting the order ({exc.message}). "
                f"It may still have received it: look for external id {order.id} in the vendor dashboard "
                "before ordering again."
            )
        await _transition(db, order, S.FAILED, source="vendor", detail=reason)
        await record_audit(
            db,
            actor_user_id=actor_user_id,
            org_id=order.org_id,
            action="proof_order.submitted",
            target_type="proof_order",
            target_id=order.id,
            metadata={**audit_meta, "outcome": "failed"},
            ip=ip,
        )
        await db.flush()
        return order

    order.vendor_order_id = submission.vendor_order_id
    await _transition(
        db,
        order,
        S.SUBMITTED,
        source="user",
        detail=f"Submitted to {order.vendor} as job {submission.vendor_order_id}.",
    )
    await apply_vendor_status(db, order, submission.status)
    await record_audit(
        db,
        actor_user_id=actor_user_id,
        org_id=order.org_id,
        action="proof_order.submitted",
        target_type="proof_order",
        target_id=order.id,
        metadata={**audit_meta, "outcome": "submitted", "vendor_order_id": submission.vendor_order_id},
        ip=ip,
    )
    await db.flush()
    return order


async def cancel_order(
    db: AsyncSession,
    order: ProofOrder,
    *,
    actor_user_id: uuid.UUID | str | None,
    ip: str | None = None,
) -> ProofOrder:
    if ProofOrderStatus(order.status) not in CANCELLABLE:
        raise IllegalTransitionConflict(
            f"A proof order can be cancelled only before production starts; this one is {order.status}."
        )
    if order.status == S.SUBMITTED.value and order.vendor_order_id:
        vendor = require_vendor()
        _require_same_vendor(order, vendor)
        try:
            vs = await vendor.cancel(order.vendor_order_id)
        except VendorError as exc:
            if exc.retryable:
                raise VendorRequestError(f"The print vendor could not be reached to cancel: {exc.message}") from exc
            raise IllegalTransitionConflict(f"The print vendor refused the cancellation: {exc.message}") from exc
        if vs.status != S.CANCELLED:
            raise IllegalTransitionConflict(
                f"The print vendor did not cancel the order; it reports {vs.vendor_status}."
            )
        order.vendor_status = vs.vendor_status
        detail = f"Cancelled at {order.vendor}."
    else:
        detail = "Cancelled before submission."
    await _transition(db, order, S.CANCELLED, source="user", detail=detail)
    await record_audit(
        db,
        actor_user_id=actor_user_id,
        org_id=order.org_id,
        action="proof_order.cancelled",
        target_type="proof_order",
        target_id=order.id,
        metadata={"vendor": order.vendor, "vendor_order_id": order.vendor_order_id},
        ip=ip,
    )
    await db.flush()
    return order


async def mark_delivered(db: AsyncSession, order: ProofOrder) -> ProofOrder:
    """The author confirms the copy arrived (Lulu reports no delivery status)."""
    try:
        await _transition(db, order, S.DELIVERED, source="user", detail="Delivery confirmed by the author.")
    except IllegalTransitionError as exc:
        raise IllegalTransitionConflict(str(exc)) from exc
    await db.flush()
    return order


async def refresh_order(db: AsyncSession, order: ProofOrder) -> ProofOrder:
    """Ask the vendor for this order's status now (the poll, for one order)."""
    if ProofOrderStatus(order.status) not in POLLABLE or not order.vendor_order_id:
        raise IllegalTransitionConflict(f"There is nothing to refresh for a proof order that is {order.status}.")
    vendor = require_vendor()
    _require_same_vendor(order, vendor)
    try:
        vs = await vendor.get_status(order.vendor_order_id)
    except VendorError as exc:
        raise VendorRequestError(f"The print vendor could not report the status: {exc.message}") from exc
    await apply_vendor_status(db, order, vs)
    await db.flush()
    return order


async def poll_orders(db: AsyncSession, *, order_id: uuid.UUID | None = None) -> dict[str, Any]:
    """Poll the vendor for every open order (or one). Used by ``proof_orders.poll``.

    Crosses orgs by design: the Celery task runs inside a tenant bypass and
    every write names the order's own org.
    """
    try:
        vendor = get_vendor()
    except VendorNotConfiguredError as exc:
        return {"skipped": str(exc), "polled": 0}

    stmt = (
        select(ProofOrder)
        .where(
            ProofOrder.status.in_([s.value for s in POLLABLE]),
            ProofOrder.vendor_order_id.is_not(None),
            ProofOrder.vendor == vendor.name,
            ProofOrder.deleted_at.is_(None),
        )
        .order_by(ProofOrder.last_polled_at.asc().nulls_first(), ProofOrder.created_at.asc())
        .limit(POLL_BATCH)
    )
    if order_id is not None:
        stmt = stmt.where(ProofOrder.id == order_id)
    orders = (await db.execute(stmt)).scalars().all()

    counts = {"polled": 0, "advanced": 0, "unchanged": 0, "refused": 0, "errors": 0}
    for order in orders:
        counts["polled"] += 1
        try:
            vs = await vendor.get_status(order.vendor_order_id or "")
        except VendorError as exc:
            counts["errors"] += 1
            logger.warning("proof order %s: status poll failed: %s", order.id, exc.message)
            continue
        outcome = await apply_vendor_status(db, order, vs)
        counts[outcome] += 1
        await db.flush()
    return counts
