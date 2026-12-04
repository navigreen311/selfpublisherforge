"""P-22 -- expenses and estimated quarterly figures.

Mounted by ``main.py`` at ``/api/v1/tax`` (tag ``tax``). Do not add an
``include_router`` call anywhere else -- the registration block in
``main.py`` is frozen.

  GET    /expense-categories
  GET    /expenses?tax_year=            list + per-category totals
  POST   /expenses
  GET    /expenses/{id}
  PATCH  /expenses/{id}
  DELETE /expenses/{id}                 audited (tax.expense.deleted)
  GET    /estimates?tax_year=&currency=&assumed_rate=
  GET    /estimates/export.csv?…        the same figures as CSV

Every figure response carries ``disclaimer``. Tax document generation (the
old ``/documents/*`` of PR #24) is out of scope (plan GAP-1).
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.dependencies import require_role
from app.database import get_db
from app.modules.tax import service
from app.modules.tax.models import EXPENSE_CATEGORIES
from app.modules.tax.schemas import (
    ExpenseCategoriesResponse,
    ExpenseCreate,
    ExpenseListResponse,
    ExpenseOut,
    ExpenseUpdate,
    QuarterlyEstimatesResponse,
)

router = APIRouter()

# Tax figures and expenses are the organisation's finances: owners, admins
# and editors (the roles that may import royalties). Writers and viewers get 403.
TAX_ROLES = ("owner", "admin", "editor")

_NOT_FOUND = "Expense not found"


def _this_year() -> int:
    return datetime.now(UTC).year


@router.get("/expense-categories", response_model=ExpenseCategoriesResponse, summary="Expense categories")
async def expense_categories(current_user: dict = Depends(require_role(*TAX_ROLES))) -> ExpenseCategoriesResponse:
    return ExpenseCategoriesResponse(categories=list(EXPENSE_CATEGORIES))


@router.get("/expenses", response_model=ExpenseListResponse, summary="List expenses for a tax year")
async def list_expenses(
    tax_year: int = Query(default_factory=_this_year, ge=2000, le=2100),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*TAX_ROLES)),
) -> ExpenseListResponse:
    return await service.list_expenses(db, current_user["org_id"], tax_year)


@router.post("/expenses", response_model=ExpenseOut, status_code=status.HTTP_201_CREATED, summary="Record an expense")
async def create_expense(
    body: ExpenseCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*TAX_ROLES)),
) -> ExpenseOut:
    try:
        expense = await service.create_expense(db, current_user["org_id"], current_user.get("user_id"), body)
    except service.BookNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="book_id not found") from exc
    return ExpenseOut.model_validate(expense)


@router.get("/expenses/{expense_id}", response_model=ExpenseOut, summary="Get an expense")
async def get_expense(
    expense_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*TAX_ROLES)),
) -> ExpenseOut:
    expense = await service.get_expense(db, current_user["org_id"], expense_id)
    if expense is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)
    return ExpenseOut.model_validate(expense)


@router.patch("/expenses/{expense_id}", response_model=ExpenseOut, summary="Update an expense")
async def update_expense(
    expense_id: UUID,
    body: ExpenseUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*TAX_ROLES)),
) -> ExpenseOut:
    try:
        expense = await service.update_expense(db, current_user["org_id"], expense_id, body)
    except service.BookNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="book_id not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    if expense is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)
    return ExpenseOut.model_validate(expense)


@router.delete("/expenses/{expense_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete an expense")
async def delete_expense(
    expense_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*TAX_ROLES)),
) -> Response:
    snapshot = await service.delete_expense(db, current_user["org_id"], expense_id)
    if snapshot is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)
    await record_audit(
        db,
        actor_user_id=current_user.get("user_id"),
        org_id=current_user["org_id"],
        action="tax.expense.deleted",
        target_type="tax_expense",
        target_id=expense_id,
        metadata=snapshot,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/estimates",
    response_model=QuarterlyEstimatesResponse,
    summary="Quarterly estimated-payment figures",
    description="Estimates only, with the method and the disclaimer in the response.",
)
async def estimates(
    tax_year: int = Query(default_factory=_this_year, ge=2000, le=2100),
    currency: str = Query(default="USD", min_length=3, max_length=3, pattern="^[A-Za-z]{3}$"),
    assumed_rate: Decimal | None = Query(
        default=None, ge=0, le=0.6, description="Combined rate as a fraction, e.g. 0.25"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*TAX_ROLES)),
) -> QuarterlyEstimatesResponse:
    return await service.quarterly_estimates(
        db, current_user["org_id"], tax_year=tax_year, currency=currency, assumed_rate=assumed_rate
    )


@router.get(
    "/estimates/export.csv",
    summary="Export quarterly estimates as CSV",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV with the disclaimer and method rows"}},
)
async def export_estimates(
    tax_year: int = Query(default_factory=_this_year, ge=2000, le=2100),
    currency: str = Query(default="USD", min_length=3, max_length=3, pattern="^[A-Za-z]{3}$"),
    assumed_rate: Decimal | None = Query(default=None, ge=0, le=0.6),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*TAX_ROLES)),
) -> Response:
    figures = await service.quarterly_estimates(
        db, current_user["org_id"], tax_year=tax_year, currency=currency, assumed_rate=assumed_rate
    )
    return Response(
        content=service.estimates_to_csv(figures),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="estimated-tax-{tax_year}-{figures.currency}.csv"',
            "Cache-Control": "no-store",
        },
    )
