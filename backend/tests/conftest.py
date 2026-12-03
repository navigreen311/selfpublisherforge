"""Shared test fixtures for the backend test suite."""

from __future__ import annotations

import os

# The suite runs against in-memory SQLite. app/database.py carries a complete
# portability shim for that (generic Uuid, JSON-backed ARRAY/JSONB, stripped
# gen_random_uuid() server defaults), but it is gated on the configured
# DATABASE_URL. get_settings() is lru_cached, so this has to be set before the
# first `app.*` import or the shim never engages and Postgres-only types reach
# the SQLite driver — which is why binding a uuid.UUID used to fail outright.
#
# It is assigned, not setdefault'ed. The engine below is unconditionally
# SQLite, so the environment must say so unconditionally too. CI exports a
# Postgres DATABASE_URL for the migration-validation step, and with setdefault
# that value survived into the pytest process: the shim stayed off, the SQLite
# engine was handed real JSONB/ARRAY/UUID types, and ~200 tests failed on
# "type 'UUID' is not supported" — none of which reproduced locally, because
# locally nothing exported DATABASE_URL.
TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["ENVIRONMENT"] = "test"

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncGenerator, Generator
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.dialects.postgresql import (
    ARRAY as PG_ARRAY,
)
from sqlalchemy.dialects.postgresql import (
    JSONB,
)
from sqlalchemy.dialects.postgresql import (
    UUID as PG_UUID,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

# ---------------------------------------------------------------------------
# Register SQLite-compatible type compilation for PostgreSQL-specific types
# ---------------------------------------------------------------------------
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.types import ARRAY as SA_ARRAY

# Ensure all models are imported so Base.metadata knows about them
from app.database import Base, get_db
from app.main import create_app


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(element, compiler, **kw):
    """JSONB -> JSON on SQLite."""
    return "JSON"


@compiles(PG_ARRAY, "sqlite")
def _compile_array_sqlite(element, compiler, **kw):
    """PostgreSQL ARRAY -> TEXT on SQLite."""
    return "TEXT"


@compiles(SA_ARRAY, "sqlite")
def _compile_generic_array_sqlite(element, compiler, **kw):
    """Generic sqlalchemy.ARRAY -> TEXT on SQLite.

    Ten model modules import ARRAY from sqlalchemy rather than from
    sqlalchemy.dialects.postgresql, so the PG_ARRAY rule above never applied
    to them and every fixture touching those tables failed to create a schema.
    """
    return "TEXT"


@compiles(PG_UUID, "sqlite")
def _compile_pg_uuid_sqlite(element, compiler, **kw):
    """PostgreSQL UUID -> CHAR(32) on SQLite."""
    return "CHAR(32)"


# ---------------------------------------------------------------------------
# In-memory SQLite for tests (async via aiosqlite)
# ---------------------------------------------------------------------------

engine = create_async_engine(TEST_DATABASE_URL, echo=False)
TestingSessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


# ---------------------------------------------------------------------------
# Neutralize PostgreSQL-specific indexes before table creation on SQLite
# ---------------------------------------------------------------------------


def _is_pg_only_index(idx) -> bool:
    """Return True if the index uses PostgreSQL-specific features that
    would cause a syntax error on SQLite (GIN, BRIN, partial, trgm, etc.)."""
    dialect_opts = getattr(idx, "dialect_options", {})
    pg_opts = dialect_opts.get("postgresql", {})

    # postgresql_using (gin, brin, gist, etc.)
    if pg_opts.get("using"):
        return True

    # postgresql_where (partial indexes)
    if pg_opts.get("where") is not None:
        return True

    # postgresql_ops (e.g. gin_trgm_ops)
    if pg_opts.get("ops"):
        return True

    # Also check older-style attributes for compatibility
    kw = getattr(idx, "kwargs", {})
    if kw.get("postgresql_using"):
        return True
    if kw.get("postgresql_where") is not None:
        return True
    return bool(kw.get("postgresql_ops"))


@event.listens_for(Base.metadata, "before_create")
def _patch_for_sqlite(target, connection, **kw):
    """Adjust PostgreSQL-specific schema features when running on SQLite.

    This handles:
    1. Removing server_default values that use PG-specific functions
       (gen_random_uuid, NOW(), etc.)
    2. Removing PostgreSQL-specific indexes (GIN, BRIN, partial, trgm)
    3. Stripping ARRAY server_defaults like '{}' that SQLite cannot parse
    """
    if connection.dialect.name != "sqlite":
        return

    for table in target.tables.values():
        # ---- Fix columns ----
        for column in table.columns:
            if column.server_default is not None:
                sd = column.server_default
                sd_text = ""
                if hasattr(sd, "arg"):
                    sd_text = str(sd.arg.text) if hasattr(sd.arg, "text") else str(sd.arg)

                # Strip PG-only function calls in server_default
                pg_functions = ["gen_random_uuid", "uuid_generate"]
                if (
                    any(fn in sd_text.lower() for fn in pg_functions)
                    or isinstance(column.type, PG_ARRAY | SA_ARRAY)
                    and sd_text.strip().strip("'\"") in ("{}", "[]")
                ):
                    column.server_default = None

        # ---- Remove PG-only indexes ----
        pg_indexes = [idx for idx in table.indexes if _is_pg_only_index(idx)]
        for idx in pg_indexes:
            table.indexes.discard(idx)

        # ---- Deduplicate indexes by name ----
        # When two model files define the same table with extend_existing,
        # duplicate Index objects (same name) can accumulate and cause
        # "index already exists" errors on SQLite.
        seen_names: set[str] = set()
        dupes = []
        for idx in table.indexes:
            if idx.name in seen_names:
                dupes.append(idx)
            else:
                seen_names.add(idx.name)
        for idx in dupes:
            table.indexes.discard(idx)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    """Create a single event loop for the whole test session."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture(scope="function")
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield a fresh database session with tables created/dropped per test."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with TestingSessionLocal() as session:
        yield session

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest_asyncio.fixture(scope="function")
async def client(db_session: AsyncSession) -> AsyncGenerator[AsyncClient, None]:
    """Yield an HTTP test client with the DB dependency overridden."""

    logger = logging.getLogger(__name__)

    async def _override_get_db():
        try:
            yield db_session
            await db_session.commit()
        except (SQLAlchemyError, ValueError, TypeError, KeyError) as exc:
            logger.error("DB error in test session override: %s", exc, exc_info=True)
            await db_session.rollback()
            raise

    app = create_app()
    app.dependency_overrides[get_db] = _override_get_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac

    app.dependency_overrides.clear()


@pytest_asyncio.fixture(scope="function")
async def db_engine():
    """Yield the async engine after creating all tables, then drop them."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest_asyncio.fixture(scope="function")
async def db(db_engine) -> AsyncGenerator[AsyncSession, None]:
    """Yield a database session (alias used by integration tests)."""
    async with TestingSessionLocal() as session:
        yield session


@pytest.fixture
def org_id() -> uuid.UUID:
    """Return the placeholder org ID used by the routers."""
    return uuid.UUID("00000000-0000-0000-0000-000000000001")


def make_review(
    org_id: uuid.UUID | None = None,
    book_id: uuid.UUID | None = None,
    source: str = "amazon",
    star_rating: float = 3.0,
    body: str = "",
    sentiment: str | None = None,
    sentiment_score: float | None = None,
    is_competitor: bool = False,
    review_date=None,
    **kwargs,
):
    """Factory helper to create a BookReview ORM instance for tests."""
    from datetime import datetime

    from app.modules.review_intelligence.models import BookReview

    return BookReview(
        org_id=org_id or uuid.uuid4(),
        book_id=book_id or uuid.uuid4(),
        source=source,
        star_rating=star_rating,
        body=body,
        sentiment=sentiment,
        sentiment_score=sentiment_score,
        is_competitor=is_competitor,
        review_date=review_date or datetime.now(UTC),
        **kwargs,
    )


async def populate_server_defaults(obj, *_args, **_kwargs):
    """Stand in for what a real flush + refresh fills in.

    Suites that mock the session with ``AsyncMock`` get a no-op ``refresh``, so
    a freshly added model still has ``id``/``created_at``/``updated_at`` set to
    None — and the service then hands that to a response schema that requires
    all three. Wire this in as ``db.refresh``'s side effect:

        db.refresh = AsyncMock(side_effect=populate_server_defaults)
    """
    now = datetime.now(UTC)
    for attr, value in (("id", uuid.uuid4()), ("created_at", now), ("updated_at", now)):
        if getattr(obj, attr, None) is None:
            with contextlib.suppress(AttributeError):
                setattr(obj, attr, value)


def pytest_sessionfinish(session, exitstatus):
    """Dispose the test engine so the process can actually exit.

    aiosqlite runs each connection on its own **non-daemon** thread. Pooled
    connections are never closed on their own, so those threads sit blocked on
    their queue forever and CPython refuses to exit while they live: pytest
    prints its summary, returns its exit code, and the process then hangs.

    On a developer's machine that looks like a slow test run. In CI it burned
    the job's entire six-hour budget after a session that took sixteen seconds.

    Disposing only this module's ``engine`` is not enough: tests/voiceforge's
    conftest and several integration modules build their own module-level
    engines, and any one of them left undisposed hangs the process the same
    way. So every live AsyncEngine is disposed, not just ours.
    """
    import asyncio
    import gc

    from sqlalchemy.ext.asyncio import AsyncEngine

    async def _dispose_all() -> None:
        # type(), not isinstance(): isinstance() reads __class__, which some
        # lazy import proxies (anthropic's) answer by importing optional deps.
        engines = {id(o): o for o in gc.get_objects() if issubclass(type(o), AsyncEngine)}
        for eng in engines.values():
            await eng.dispose()

    asyncio.run(_dispose_all())


# ---------------------------------------------------------------------------
# Two-org fixtures for the parallel build
# ---------------------------------------------------------------------------
#
# Every package in the run adds tenant-scoped tables, and the test that
# actually matters for each of them is the same one: can org B reach org A's
# row? That test is impossible to write against a single org, and the existing
# `org_id` fixture is a bare placeholder UUID with no Organization behind it —
# fine for a unit test that only needs a value to filter on, useless for
# proving isolation.
#
# So: two real orgs, a real owner in each, and a bearer token per user that
# the app's own dependency will accept. Nothing here is specific to a package.
#
# The negative case is the point. A test that only checks "org A can read its
# own row" passes just as well against a query with no org filter at all,
# which is exactly the bug it was supposed to catch.


@pytest_asyncio.fixture
async def org_a(db_session):
    """An organization, with an owner. Use together with `org_b`."""
    return await _make_org(db_session, "Org A", "org-a")


@pytest_asyncio.fixture
async def org_b(db_session):
    """A second, unrelated organization. Nothing in it belongs to `org_a`."""
    return await _make_org(db_session, "Org B", "org-b")


async def _make_org(session, name: str, slug: str):
    """Create an organization and its owner, and return both plus a token."""
    from datetime import timedelta

    from app.core.security import create_access_token, hash_password
    from app.models.organization import Organization
    from app.models.user import User, UserSession

    org = Organization(id=uuid.uuid4(), name=name, slug=slug)
    session.add(org)
    await session.flush()

    user = User(
        id=uuid.uuid4(),
        org_id=org.id,
        email=f"owner@{slug}.test",
        password_hash=hash_password("not-a-real-password"),
        name=f"{name} Owner",
        role="owner",
        is_active=True,
    )
    session.add(user)
    await session.flush()

    # get_current_user requires a live session bound into the token (`sid`).
    login = UserSession(id=uuid.uuid4(), user_id=user.id, expires_at=datetime.now(UTC) + timedelta(days=7))
    session.add(login)
    await session.flush()

    token = create_access_token({"sub": str(user.id), "org_id": str(org.id), "role": "owner", "sid": str(login.id)})
    return _Tenant(org=org, user=user, token=token)


class _Tenant:
    """An org, its owner, and an Authorization header that works for them."""

    __slots__ = ("org", "token", "user")

    def __init__(self, org, user, token):
        self.org = org
        self.user = user
        self.token = token

    @property
    def org_id(self) -> uuid.UUID:
        return self.org.id

    @property
    def user_id(self) -> uuid.UUID:
        return self.user.id

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def __repr__(self) -> str:
        return f"<Tenant {self.org.slug} org_id={self.org.id}>"


# ---------------------------------------------------------------------------
# Tenant guard fixtures (P-00, decision D-6)
# ---------------------------------------------------------------------------
#
# The guard (app/core/tenant.py) refuses any query on a TenantModel table that
# has no org context. Inside a request, get_current_user sets that context.
# A test that calls a service directly has no request, so it must say which
# org it is acting as -- or that it deliberately crosses orgs:
#
#     async def test_x(db_session, tenant_ctx):
#         with tenant_ctx(org_id):
#             await service.list_things(db_session, org_id)
#
#     pytestmark = pytest.mark.usefixtures("tenant_bypass")   # whole module
#
# A test that overrides get_current_user uses tests.tenant_helpers.as_tenant_user.


@pytest.fixture
def tenant_ctx():
    """Return the ``tenant_context`` context manager (act as one org)."""
    from app.core.tenant import tenant_context

    return tenant_context


@pytest.fixture
def tenant_bypass():
    """Run the whole test body inside ``tenant_bypass("pytest: ...")``."""
    from app.core.tenant import tenant_bypass as _bypass

    with _bypass("pytest: test body crosses orgs deliberately"):
        yield


@pytest.fixture(autouse=True)
def _reset_tenant_state():
    """Every test starts with no org context and no bypass, and leaves none.

    ASGITransport runs requests in the test's own task, so without this a
    context set during one test could leak into the next one on the same
    xdist worker.
    """
    from app.core.tenant import clear_tenant_state, reset_tenant_state

    token = clear_tenant_state()
    yield
    reset_tenant_state(token)


@pytest.fixture
def celery_eager():
    """Run Celery tasks synchronously in-process for the duration of a test.

    ``task.delay()`` then executes the task body immediately and re-raises its
    exceptions. Tasks enter a tenant bypass via the worker signal handlers in
    app/tasks/__init__.py, exactly as in a real worker.
    """
    from app.tasks import celery_app

    previous = (celery_app.conf.task_always_eager, celery_app.conf.task_eager_propagates)
    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = True
    try:
        yield celery_app
    finally:
        celery_app.conf.task_always_eager, celery_app.conf.task_eager_propagates = previous
