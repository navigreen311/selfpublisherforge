"""Tax module service: expense CRUD and quarterly estimated-payment figures.

Estimated payments
------------------
US-style quarterly estimates, computed on read and never stored:

* periods are the IRS estimated-tax payment periods (Jan 1-Mar 31, Apr 1-May 31,
  Jun 1-Aug 31, Sep 1-Dec 31), with the nominal due dates Apr 15, Jun 15,
  Sep 15 and Jan 15 of the following year (a due date that falls on a weekend
  or holiday moves; the figures do not try to know that);
* income = sum of ``royalty_records.net_revenue`` whose reported sales period
  starts in the period (accrual by sales period, not by payment date);
* expenses = sum of ``tax_expenses.amount`` dated in the period;
* estimated payment = max(income - expenses, 0) x the assumed rate, rounded
  half-up to cents. The rate is the caller's (``assumed_rate``) or a stated
  placeholder default. No brackets, self-employment tax split, credits or
  safe-harbour rules are modelled -- the method string says so.

Only one currency is computed at a time; amounts in other currencies are
counted in ``excluded_currencies``, never converted or added.
"""

from __future__ import annotations

import csv
import io
import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.analytics.models import RoyaltyRecord
from app.modules.royalties.service import to_utc
from app.modules.tax.models import TaxExpense
from app.modules.tax.schemas import (
    TAX_DISCLAIMER,
    CategoryTotal,
    ExcludedCurrency,
    ExpenseCreate,
    ExpenseListResponse,
    ExpenseOut,
    ExpenseUpdate,
    QuarterEstimate,
    QuarterlyEstimatesResponse,
)

_CENTS = Decimal("0.01")
_ZERO = Decimal("0.00")
DEFAULT_ASSUMED_RATE = Decimal("0.25")


def _q(value: Decimal) -> Decimal:
    return value.quantize(_CENTS, rounding=ROUND_HALF_UP)


def estimate_periods(tax_year: int) -> list[tuple[int, date, date, date]]:
    """``(quarter, first day, last day inclusive, nominal due date)`` for a tax year."""
    return [
        (1, date(tax_year, 1, 1), date(tax_year, 3, 31), date(tax_year, 4, 15)),
        (2, date(tax_year, 4, 1), date(tax_year, 5, 31), date(tax_year, 6, 15)),
        (3, date(tax_year, 6, 1), date(tax_year, 8, 31), date(tax_year, 9, 15)),
        (4, date(tax_year, 9, 1), date(tax_year, 12, 31), date(tax_year + 1, 1, 15)),
    ]


def quarter_for(day: date) -> int:
    for quarter, first, last, _due in estimate_periods(day.year):
        if first <= day <= last:
            return quarter
    raise ValueError(day)  # pragma: no cover - the periods cover the year


def method_description(rate: Decimal, rate_source: str) -> str:
    source = "the rate you supplied" if rate_source == "user" else "a placeholder default -- set your own"
    return (
        "Per IRS estimated-tax period: income = net royalties whose sales period starts in the period; "
        "expenses = recorded expenses dated in the period; estimated payment = max(income - expenses, 0) "
        f"x {rate * 100:.2f}% ({source}). No brackets, self-employment tax, credits or safe-harbour rules "
        "are modelled. Other currencies are excluded, not converted."
    )


# ---------------------------------------------------------------------------
# Expenses
# ---------------------------------------------------------------------------


async def _book_belongs_to_org(db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID) -> bool:
    from app.models.project import Book, Project

    row = (
        await db.execute(
            select(Book.id)
            .join(Project, Project.id == Book.project_id)
            .where(Book.id == book_id, Project.org_id == org_id)
        )
    ).first()
    return row is not None


class BookNotFoundError(LookupError):
    pass


async def create_expense(
    db: AsyncSession, org_id: uuid.UUID, actor_user_id: uuid.UUID | None, payload: ExpenseCreate
) -> TaxExpense:
    if payload.book_id is not None and not await _book_belongs_to_org(db, org_id, payload.book_id):
        raise BookNotFoundError(payload.book_id)
    expense = TaxExpense(
        org_id=org_id,
        category=payload.category,
        description=payload.description,
        vendor=payload.vendor,
        amount=_q(payload.amount),
        currency=payload.currency,
        expense_date=payload.expense_date,
        tax_year=payload.expense_date.year,
        book_id=payload.book_id,
        notes=payload.notes,
        created_by=actor_user_id,
    )
    db.add(expense)
    await db.flush()
    await db.refresh(expense)
    return expense


async def get_expense(db: AsyncSession, org_id: uuid.UUID, expense_id: uuid.UUID) -> TaxExpense | None:
    return (
        await db.execute(
            select(TaxExpense).where(
                TaxExpense.id == expense_id, TaxExpense.org_id == org_id, TaxExpense.deleted_at.is_(None)
            )
        )
    ).scalar_one_or_none()


async def update_expense(
    db: AsyncSession, org_id: uuid.UUID, expense_id: uuid.UUID, payload: ExpenseUpdate
) -> TaxExpense | None:
    expense = await get_expense(db, org_id, expense_id)
    if expense is None:
        return None
    changes = payload.model_dump(exclude_unset=True)
    for required in ("category", "description", "amount", "currency", "expense_date"):
        if required in changes and changes[required] is None:
            raise ValueError(f"{required} cannot be null")
    if changes.get("book_id") is not None and not await _book_belongs_to_org(db, org_id, changes["book_id"]):
        raise BookNotFoundError(changes["book_id"])
    for name, value in changes.items():
        if name == "amount":
            value = _q(value)
        setattr(expense, name, value)
    expense.tax_year = expense.expense_date.year
    await db.flush()
    await db.refresh(expense)
    return expense


async def delete_expense(db: AsyncSession, org_id: uuid.UUID, expense_id: uuid.UUID) -> dict[str, Any] | None:
    """Hard-delete; returns what the audit row records about it (no notes/vendor)."""
    expense = await get_expense(db, org_id, expense_id)
    if expense is None:
        return None
    snapshot = {
        "category": expense.category,
        "amount": str(expense.amount),
        "currency": expense.currency,
        "expense_date": expense.expense_date.isoformat(),
        "tax_year": expense.tax_year,
    }
    await db.delete(expense)
    await db.flush()
    return snapshot


async def list_expenses(db: AsyncSession, org_id: uuid.UUID, tax_year: int) -> ExpenseListResponse:
    rows = list(
        (
            await db.execute(
                select(TaxExpense)
                .where(TaxExpense.org_id == org_id, TaxExpense.tax_year == tax_year, TaxExpense.deleted_at.is_(None))
                .order_by(TaxExpense.expense_date.desc(), TaxExpense.created_at.desc())
            )
        ).scalars()
    )
    totals: dict[tuple[str, str], list[Any]] = defaultdict(lambda: [_ZERO, 0])
    for e in rows:
        acc = totals[(e.category, e.currency)]
        acc[0] += Decimal(str(e.amount))
        acc[1] += 1
    return ExpenseListResponse(
        tax_year=tax_year,
        items=[ExpenseOut.model_validate(e) for e in rows],
        totals_by_category=[
            CategoryTotal(category=cat, currency=cur, amount=_q(v[0]), count=v[1])
            for (cat, cur), v in sorted(totals.items())
        ],
    )


# ---------------------------------------------------------------------------
# Quarterly estimates
# ---------------------------------------------------------------------------


async def quarterly_estimates(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    tax_year: int,
    currency: str = "USD",
    assumed_rate: Decimal | None = None,
) -> QuarterlyEstimatesResponse:
    currency = currency.upper()
    rate_source = "default" if assumed_rate is None else "user"
    rate = DEFAULT_ASSUMED_RATE if assumed_rate is None else assumed_rate

    year_start = datetime.combine(date(tax_year, 1, 1), time.min, tzinfo=UTC)
    year_end = datetime.combine(date(tax_year + 1, 1, 1), time.min, tzinfo=UTC)

    income: dict[int, Decimal] = defaultdict(lambda: _ZERO)
    other_royalties: dict[str, int] = defaultdict(int)
    royalty_rows = (
        await db.execute(
            select(
                RoyaltyRecord.currency,
                RoyaltyRecord.period_start,
                func.coalesce(func.sum(RoyaltyRecord.net_revenue), 0).label("net"),
                func.count(RoyaltyRecord.id).label("n"),
            )
            .where(
                RoyaltyRecord.org_id == org_id,
                RoyaltyRecord.deleted_at.is_(None),
                RoyaltyRecord.period_start >= year_start - timedelta(days=1),
                RoyaltyRecord.period_start < year_end + timedelta(days=1),
            )
            .group_by(RoyaltyRecord.currency, RoyaltyRecord.period_start)
        )
    ).all()
    has_data = False
    for row in royalty_rows:
        day = to_utc(row.period_start).date()
        if day.year != tax_year:
            continue  # the SQL window is padded a day for timezone safety
        if row.currency.upper() != currency:
            other_royalties[row.currency.upper()] += int(row.n)
            continue
        has_data = True
        income[quarter_for(day)] += Decimal(str(row.net))

    expenses: dict[int, Decimal] = defaultdict(lambda: _ZERO)
    other_expenses: dict[str, int] = defaultdict(int)
    for e in (
        await db.execute(
            select(TaxExpense.currency, TaxExpense.expense_date, TaxExpense.amount).where(
                TaxExpense.org_id == org_id, TaxExpense.tax_year == tax_year, TaxExpense.deleted_at.is_(None)
            )
        )
    ).all():
        if e.currency.upper() != currency:
            other_expenses[e.currency.upper()] += 1
            continue
        has_data = True
        expenses[quarter_for(e.expense_date)] += Decimal(str(e.amount))

    quarters: list[QuarterEstimate] = []
    for quarter, first, last, due in estimate_periods(tax_year):
        q_income = _q(income[quarter])
        q_expenses = _q(expenses[quarter])
        net = q_income - q_expenses
        quarters.append(
            QuarterEstimate(
                quarter=quarter,
                period_start=first,
                period_end=last,
                due_date=due,
                income=q_income,
                expenses=q_expenses,
                net_profit=net,
                estimated_payment=_q(max(net, _ZERO) * rate),
            )
        )

    excluded = [
        ExcludedCurrency(currency=cur, royalty_records=other_royalties.get(cur, 0), expenses=other_expenses.get(cur, 0))
        for cur in sorted(set(other_royalties) | set(other_expenses))
    ]
    return QuarterlyEstimatesResponse(
        tax_year=tax_year,
        currency=currency,
        assumed_rate=rate,
        rate_source=rate_source,
        method=method_description(rate, rate_source),
        quarters=quarters,
        annual_income=sum((q.income for q in quarters), _ZERO),
        annual_expenses=sum((q.expenses for q in quarters), _ZERO),
        annual_net_profit=sum((q.net_profit for q in quarters), _ZERO),
        annual_estimated_payment=sum((q.estimated_payment for q in quarters), _ZERO),
        excluded_currencies=excluded,
        has_data=has_data,
    )


def estimates_to_csv(estimates: QuarterlyEstimatesResponse) -> str:
    """CSV of the quarterly figures. The disclaimer and method are rows in the file.

    Every cell is a number, a date or text this module wrote, so nothing
    user-supplied can reach a spreadsheet as a formula.
    """
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["Disclaimer", TAX_DISCLAIMER])
    writer.writerow(["Method", estimates.method])
    writer.writerow([])
    writer.writerow(
        [
            "tax_year",
            "quarter",
            "period_start",
            "period_end",
            "due_date",
            "currency",
            "income",
            "expenses",
            "net_profit",
            "assumed_rate",
            "estimated_payment",
        ]
    )
    for q in estimates.quarters:
        writer.writerow(
            [
                estimates.tax_year,
                f"Q{q.quarter}",
                q.period_start.isoformat(),
                q.period_end.isoformat(),
                q.due_date.isoformat(),
                estimates.currency,
                q.income,
                q.expenses,
                q.net_profit,
                estimates.assumed_rate,
                q.estimated_payment,
            ]
        )
    writer.writerow(
        [
            estimates.tax_year,
            "TOTAL",
            "",
            "",
            "",
            estimates.currency,
            estimates.annual_income,
            estimates.annual_expenses,
            estimates.annual_net_profit,
            estimates.assumed_rate,
            estimates.annual_estimated_payment,
        ]
    )
    for excluded in estimates.excluded_currencies:
        writer.writerow(
            [
                "Excluded",
                f"{excluded.currency}: {excluded.royalty_records} royalty record(s), "
                f"{excluded.expenses} expense(s) not converted or included",
            ]
        )
    return out.getvalue()
