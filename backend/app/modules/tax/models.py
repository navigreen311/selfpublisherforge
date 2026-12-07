"""SQLAlchemy models for the tax module (P-05, roadmap P-22).

One table: ``tax_expenses``, the deductible business expenses an author
records against a tax year. Quarterly estimate figures are computed on read
from ``royalty_records`` and this table; nothing derived is stored.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, ForeignKey, Index, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import TenantModel

# Kept as plain strings (not a DB enum) so adding a category is not a migration.
EXPENSE_CATEGORIES: tuple[str, ...] = (
    "advertising",
    "cover_design",
    "editing",
    "formatting",
    "illustration",
    "isbn_and_barcodes",
    "author_copies",
    "marketing",
    "software",
    "professional_fees",
    "education",
    "office",
    "travel",
    "other",
)


class TaxExpense(TenantModel):
    """A deductible business expense, self-reported by the organisation."""

    __tablename__ = "tax_expenses"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    category: Mapped[str] = mapped_column(String(50), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    vendor: Mapped[str | None] = mapped_column(String(200), nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="USD", server_default="USD")
    expense_date: Mapped[date] = mapped_column(Date, nullable=False)
    # Derived from expense_date on write; indexed for the per-year views.
    tax_year: Mapped[int] = mapped_column(Integer, nullable=False)
    book_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("books.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_tax_expenses_amount_positive"),
        Index("ix_tax_expenses_org_year", "org_id", "tax_year"),
        Index("ix_tax_expenses_org_date", "org_id", "expense_date"),
    )
