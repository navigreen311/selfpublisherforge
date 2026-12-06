"""FX-02: org scoping that is easiest to prove below the HTTP layer.

* competitor_finder: analysing a competitor book needs the caller's own row.
* portfolio_economics: audience endpoints now require auth, `/audience/growth`
  takes the org from the token (not a query parameter), and book insights read
  nothing from another org's book.
* analytics: book performance BSR history is filtered by org.
* realtime: org-keyed WebSocket rooms only admit that org's users.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.websockets import WebSocketDisconnect

from app.core.security import create_access_token

# Tenant guard (D-6): these tests call services and query the DB directly, with
# no request to set an org context; they pass explicit org ids and test the
# services' own filters, so the test body runs inside an explicit bypass.
pytestmark = pytest.mark.usefixtures("tenant_bypass")

ORG_A = uuid.uuid4()
ORG_B = uuid.uuid4()


async def _seed_book(db: AsyncSession, org_id: uuid.UUID, **book_kw):
    from app.models.project import Book, Project, ProjectType

    project = Project(id=uuid.uuid4(), org_id=org_id, title="P", type=ProjectType.BOOK)
    db.add(project)
    await db.flush()
    book = Book(id=uuid.uuid4(), project_id=project.id, title="A's book", **book_kw)
    db.add(book)
    await db.flush()
    return book


# ---------------------------------------------------------------------------
# competitor_finder
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_competitor_analysis_refuses_other_orgs_book(db_session: AsyncSession):
    from app.models.market import CompetitorBook
    from app.modules.competitor_finder.schemas import CompetitorAnalyzeRequest
    from app.modules.competitor_finder.service import CompetitorFinderService

    book = CompetitorBook(id=uuid.uuid4(), org_id=ORG_A, asin="B0COMPA001", title="A tracks this")
    db_session.add(book)
    await db_session.flush()

    svc = CompetitorFinderService(db_session)
    with pytest.raises(ValueError, match="not found"):
        await svc.analyze_competitor(CompetitorAnalyzeRequest(book_id=book.id), ORG_B)

    assert await svc._get_book(book.id, ORG_B) is None
    assert (await svc._get_book(book.id, ORG_A)).title == "A tracks this"


# ---------------------------------------------------------------------------
# portfolio_economics
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", f"/api/v1/audience/personas/{uuid.uuid4()}"),
        ("get", f"/api/v1/audience/also-bought/{uuid.uuid4()}"),
        ("get", f"/api/v1/audience/growth?org_id={uuid.uuid4()}"),
        ("post", "/api/v1/audience/analyze"),
    ],
    # Stable ids: pytest-xdist requires every worker to collect the same test
    # ids, and the random UUIDs above made them differ per process.
    ids=["personas", "also-bought", "growth", "analyze"],
)
async def test_audience_endpoints_require_auth(client: AsyncClient, method: str, path: str):
    kwargs = {"json": {"genre": "romance"}} if method == "post" else {}
    resp = await getattr(client, method)(path, **kwargs)
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_audience_growth_uses_token_org_not_query_param(client: AsyncClient, org_a, org_b):
    seen: list[uuid.UUID] = []

    async def _fake_growth(org_id, days):
        seen.append(org_id)
        from app.modules.portfolio_economics.schemas import AudienceGrowthResponse

        return AudienceGrowthResponse.model_construct()

    with patch("app.modules.portfolio_economics.router.get_audience_growth", _fake_growth):
        await client.get(f"/api/v1/audience/growth?org_id={org_a.org_id}", headers=org_b.headers)

    assert seen == [org_b.org_id]


@pytest.mark.asyncio
async def test_book_insights_read_nothing_from_other_orgs_book(db_session: AsyncSession):
    from app.modules.portfolio_economics.audience_service import _fetch_book_insights

    book = await _seed_book(db_session, ORG_A, metadata_={"keywords": ["a-secret-keyword"]})

    other = await _fetch_book_insights(db_session, book.id, "romance", org_id=ORG_B)
    assert other["keywords"] == []

    own = await _fetch_book_insights(db_session, book.id, "romance", org_id=ORG_A)
    assert own["keywords"] == ["a-secret-keyword"]


# ---------------------------------------------------------------------------
# analytics
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_book_performance_bsr_history_is_org_scoped(db_session: AsyncSession):
    from app.modules.analytics.book_performance_service import get_book_performance
    from app.modules.analytics.models import BSRTracking

    book_id = uuid.uuid4()
    db_session.add(
        BSRTracking(
            id=uuid.uuid4(),
            org_id=ORG_A,
            book_id=book_id,
            bsr=123457,
            category_name="a-secret-category",
            recorded_at=datetime.now(UTC) - timedelta(days=1),
        )
    )
    await db_session.flush()

    other = await get_book_performance(db_session, ORG_B, book_id)
    assert "a-secret-category" not in str(other)

    own = await get_book_performance(db_session, ORG_A, book_id)
    assert "a-secret-category" in str(own)


# ---------------------------------------------------------------------------
# realtime
# ---------------------------------------------------------------------------


# P-01: the realtime endpoints now authenticate with the same checks as
# get_current_user (live session, active user, org match), which needs a
# database this minimal app does not have. These tests cover room and
# broadcast mechanics, so authentication is stubbed to "a valid JWT
# signature" here; real authentication is covered by
# tests/integration/test_p01_websocket_auth.py.
async def _stub_authenticate_websocket(websocket, token):
    from app.core.security import decode_token

    try:
        payload = decode_token(token) if token else None
    except ValueError:
        payload = None
    if not payload or not payload.get("sub"):
        await websocket.close(code=1008, reason="Invalid token")
        return None
    return {"user_id": payload["sub"], "org_id": payload.get("org_id"), "role": payload.get("role"), "session_id": None}


@pytest.fixture()
def ws_client():
    from app.modules.realtime.manager import ConnectionManager
    from app.modules.realtime.router import router

    app = FastAPI()
    app.include_router(router)
    # P-01: authentication now checks a live session in the database; this
    # test is about the org-room rule, so it is stubbed to "valid signature".
    with (
        patch("app.modules.realtime.router.manager", ConnectionManager(redis_url=None)),
        patch("app.modules.realtime.router.authenticate_websocket", _stub_authenticate_websocket),
    ):
        yield TestClient(app)


def _token(org_id: str) -> str:
    return create_access_token(data={"sub": "user-1", "org_id": org_id, "role": "owner"})


@pytest.mark.parametrize("channel", ["agents", "analytics"])
def test_org_room_rejects_other_org(ws_client: TestClient, channel: str):
    url = f"/api/v1/ws/{channel}/{ORG_A}?token={_token(str(ORG_B))}"
    with pytest.raises(WebSocketDisconnect), ws_client.websocket_connect(url) as ws:
        ws.receive_json()


@pytest.mark.parametrize("channel", ["agents", "analytics"])
def test_org_room_admits_own_org(ws_client: TestClient, channel: str):
    with ws_client.websocket_connect(f"/api/v1/ws/{channel}/{ORG_A}?token={_token(str(ORG_A))}") as ws:
        assert ws.receive_json()["type"] == "connected"
