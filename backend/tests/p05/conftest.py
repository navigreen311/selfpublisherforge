"""Fixtures for the P-05 tests (royalties, tax, forecast).

Lives in its own directory so the shared tests/conftest.py stays untouched.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "royalty_imports"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def kdp_csv() -> str:
    return fixture_text("kdp_sample.csv")


@pytest.fixture
def ingram_csv() -> str:
    return fixture_text("ingram_sample.csv")


@pytest.fixture
def d2d_csv() -> str:
    return fixture_text("d2d_sample.csv")


@pytest.fixture
def make_member(db_session):
    """Create a user with ``role`` in an existing org; return auth headers."""

    async def _make(org_id: uuid.UUID, role: str) -> dict[str, str]:
        from app.core.security import create_access_token, hash_password
        from app.models.user import User, UserSession

        user = User(
            id=uuid.uuid4(),
            org_id=org_id,
            email=f"{role}-{uuid.uuid4().hex[:8]}@example.test",
            password_hash=hash_password("not-a-real-password"),
            name=f"{role} user",
            role=role,
            is_active=True,
        )
        db_session.add(user)
        await db_session.flush()
        login = UserSession(id=uuid.uuid4(), user_id=user.id, expires_at=datetime.now(UTC) + timedelta(days=1))
        db_session.add(login)
        await db_session.flush()
        token = create_access_token({"sub": str(user.id), "org_id": str(org_id), "role": role, "sid": str(login.id)})
        return {"Authorization": f"Bearer {token}"}

    return _make


@pytest.fixture
def make_book(db_session):
    """Create a project + book in ``org_id`` with the given identifiers."""

    async def _make(org_id: uuid.UUID, *, title: str, isbn: str | None = None, asin: str | None = None):
        from app.models.project import Book, Project

        project = Project(id=uuid.uuid4(), org_id=org_id, title=title, type="book")
        db_session.add(project)
        await db_session.flush()
        book = Book(id=uuid.uuid4(), project_id=project.id, title=title, isbn=isbn, asin=asin)
        db_session.add(book)
        await db_session.flush()
        return book

    return _make


def kdp_rows(months: dict[str, str], *, title: str = "Trend Book", asin: str = "B0TREND001") -> str:
    """A minimal KDP CSV with one ebook row per month: ``{"2025-01": "100.00", ...}``."""
    lines = ["Royalty Date,ASIN,Title,Transaction Type,Units Sold,Royalty,Currency"]
    for month, amount in months.items():
        lines.append(f"{month},{asin},{title},Kindle eBook,10,{amount},USD")
    return "\n".join(lines) + "\n"
