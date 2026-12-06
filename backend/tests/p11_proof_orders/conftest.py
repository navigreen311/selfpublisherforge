"""Fixtures for the P-11 proof-order tests.

The vendor traffic is served by respx from *contract fixtures, not
recordings* (``fixtures/lulu/*.json``): bodies written from Lulu's public API
documentation. They pin the request/response shapes the adapter relies on;
they do not prove Lulu answers that way.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from app.config import get_settings
from app.core.tenant import tenant_bypass

FIXTURES = Path(__file__).parent / "fixtures" / "lulu"
BASE = "https://api.sandbox.lulu.com"


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def respond(name: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=fixture(name))


@pytest.fixture
def vendor_unset(monkeypatch):
    """PROOF_VENDOR as the coordinator ships it ("mock")."""
    monkeypatch.setattr(get_settings(), "PROOF_VENDOR", "mock")


@pytest.fixture
def lulu_api(monkeypatch):
    """PROOF_VENDOR=lulu with credentials, and a respx router for Lulu's sandbox.

    The token route is pre-wired; tests add the routes they exercise.
    """
    from app.modules.proof_orders.vendors import lulu

    monkeypatch.setattr(get_settings(), "PROOF_VENDOR", "lulu")
    monkeypatch.setenv("LULU_CLIENT_KEY", "test-client-key")
    monkeypatch.setenv("LULU_CLIENT_SECRET", "test-client-secret")
    monkeypatch.delenv("LULU_API_BASE_URL", raising=False)
    lulu._token_cache.clear()
    with respx.mock(base_url=BASE, assert_all_called=False) as router:
        router.post(lulu.AUTH_PATH).mock(return_value=respond("token.json"))
        yield router
    lulu._token_cache.clear()


ADDRESS = {
    "name": "Ada Author",
    "street1": "1 Test Street",
    "city": "Springfield",
    "state_code": "IL",
    "postcode": "62701",
    "country_code": "us",
    "phone_number": "+1 555 0100",
    "email": "ada@example.test",
}


async def seed_book_and_export(
    db,
    org_id: uuid.UUID,
    *,
    fmt: str = "pdf",
    status: str = "completed",
    file_url: str | None = "https://exports.example.test/a/book.pdf",
    page_count: int | None = 120,
    with_export: bool = True,
):
    """A project + book in ``org_id`` and (optionally) one export of it."""
    from app.models.project import Book, Project, ProjectType
    from app.modules.publishing_ops.models import ExportJob

    with tenant_bypass("pytest: seed P-11 fixtures"):
        project = Project(id=uuid.uuid4(), org_id=org_id, title="Proof project", type=ProjectType.BOOK)
        db.add(project)
        await db.flush()
        book = Book(id=uuid.uuid4(), project_id=project.id, title="The Proof Book")
        db.add(book)
        await db.flush()
        export = None
        if with_export:
            export = ExportJob(
                id=uuid.uuid4(),
                org_id=org_id,
                book_id=book.id,
                format=fmt,
                status=status,
                file_url=file_url,
                page_count=page_count,
            )
            db.add(export)
            await db.flush()
        await db.commit()
    return book, export


def create_body(book, export, **overrides) -> dict[str, Any]:
    body: dict[str, Any] = {
        "book_id": str(book.id),
        "export_job_id": str(export.id) if export is not None else str(uuid.uuid4()),
        "quantity": 1,
        "shipping_level": "MAIL",
        "cover_url": "https://exports.example.test/a/cover.pdf",
        "shipping_address": dict(ADDRESS),
    }
    body.update(overrides)
    return body
