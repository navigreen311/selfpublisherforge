import enum
import logging
import uuid
from datetime import datetime

from sqlalchemy import DateTime, event, func, text
from sqlalchemy import Enum as _SAEnum
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from app.config import get_settings

_settings_tmp = get_settings()
_is_sqlite = _settings_tmp.DATABASE_URL.startswith("sqlite")

if _is_sqlite:
    # -----------------------------------------------------------------------
    # Patch: make PostgreSQL-specific types fall back to generic equivalents
    # so every model file keeps its imports unchanged.
    # -----------------------------------------------------------------------
    import sqlalchemy.dialects.postgresql as _pg_dialect
    from sqlalchemy import JSON as _JSON
    from sqlalchemy import Uuid as _GenericUuid
    from sqlalchemy.types import TypeDecorator as _TypeDecorator

    class _PortableJSONB(_JSON):
        """Drop-in for JSONB that works on any backend."""

    class _PortableARRAY(_TypeDecorator):
        """Drop-in for ARRAY that stores as JSON text on SQLite."""

        impl = _JSON
        cache_ok = True

        def __init__(self, item_type=None, **kw):
            super().__init__()

    _pg_dialect.JSONB = _PortableJSONB  # type: ignore
    _pg_dialect.json.JSONB = _PortableJSONB  # type: ignore
    _pg_dialect.UUID = _GenericUuid  # type: ignore
    _pg_dialect.ARRAY = _PortableARRAY  # type: ignore
    _pg_dialect.array.ARRAY = _PortableARRAY  # type: ignore

    # Patch DDL compiler to strip gen_random_uuid() server defaults on SQLite
    from sqlalchemy.dialects.sqlite.base import SQLiteDDLCompiler

    _orig_get_col_spec = SQLiteDDLCompiler.get_column_specification

    def _patched_get_col_spec(self, column, **kw):
        if column.server_default is not None:
            sd_text = str(getattr(column.server_default, "arg", ""))
            if "gen_random_uuid" in sd_text:
                saved = column.server_default
                column.server_default = None
                result = _orig_get_col_spec(self, column, **kw)
                column.server_default = saved
                return result
        return _orig_get_col_spec(self, column, **kw)

    SQLiteDDLCompiler.get_column_specification = _patched_get_col_spec  # type: ignore[method-assign]  # deliberate SQLite portability patch

    # A few partial-update helpers build their statement with sqlalchemy.text()
    # and bind a uuid.UUID straight in. psycopg adapts those; sqlite3 refuses
    # with "type 'UUID' is not supported". Store them the way the Uuid column
    # type already does on SQLite — 32-char hex — so the two agree.
    import sqlite3 as _sqlite3
    import uuid as _uuid

    _sqlite3.register_adapter(_uuid.UUID, lambda u: u.hex)

del _settings_tmp

# ---------------------------------------------------------------------------
# Patch: force SQLAlchemy Enum to use .value (lowercase) instead of .name
# (uppercase) for PEP-435 enums.  The Alembic migrations create PostgreSQL
# ENUM types with lowercase values, so the ORM must match.
# ---------------------------------------------------------------------------
_orig_enum_init = _SAEnum.__init__


def _patched_enum_init(self, *enums, **kw):
    if enums and len(enums) == 1 and isinstance(enums[0], type) and issubclass(enums[0], enum.Enum):
        kw.setdefault("values_callable", lambda cls: [e.value for e in cls])
    _orig_enum_init(self, *enums, **kw)


_SAEnum.__init__ = _patched_enum_init  # type: ignore[method-assign]  # force .value over .name for PEP-435 enums

logger = logging.getLogger(__name__)

settings = get_settings()

_engine_kwargs: dict = {"echo": settings.DATABASE_ECHO}
if _is_sqlite:
    _engine_kwargs["connect_args"] = {"check_same_thread": False}

engine = create_async_engine(settings.DATABASE_URL, **_engine_kwargs)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    """Project-wide declarative base.

    A duplicate ``__tablename__`` raises ``InvalidRequestError`` at import
    (SQLAlchemy's default). This base used to inject ``extend_existing=True``
    into every model, which merged duplicate definitions silently and let a
    second mapped class replace columns the first mapper still referenced
    (decision D-1). A model that genuinely needs ``extend_existing`` must set
    it explicitly, with a comment saying why.
    """


class BaseModel(Base):
    __abstract__ = True

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)


class TenantScoped:
    """Marker for a table the tenant guard (D-6) scopes by ``org_id``.

    The guard in ``app/core/tenant.py`` keys on this class, not on
    ``TenantModel``. ``TenantModel`` carries it, so every ``TenantModel`` is
    scoped. A handful of older tables are org-owned but cannot take
    ``TenantModel``'s column set without a schema change (no ``updated_at`` /
    ``deleted_at``, or ``org_id`` as the primary key); they derive from
    ``Base`` and add this marker instead, which scopes them identically.
    Any such class must define a non-null ``org_id`` column; the one declared
    here is the default, and it is what the guard's loader criterion is
    written against (``TenantScoped.org_id``).

    ``tests/unit/test_q01_tenant_coverage.py`` asserts that every mapped class
    with an ``org_id`` column is either ``TenantScoped`` or named, with its
    reason, in ``app.core.tenant.UNSCOPED_ORG_TABLES``.
    """

    org_id: Mapped[uuid.UUID] = mapped_column(index=True)


class TenantModel(TenantScoped, BaseModel):
    __abstract__ = True


# ---------------------------------------------------------------------------
# Tenant guard (decision D-6). Installed on the Session class itself, so it
# covers every session in the process: the app's, the test suite's, Celery's
# and any script's. See app/core/tenant.py for the rules and the bypass.
# ---------------------------------------------------------------------------
@event.listens_for(Session, "do_orm_execute")
def _tenant_guard(execute_state):  # type: ignore[no-untyped-def]
    from app.core.tenant import guard_orm_execute

    guard_orm_execute(execute_state)


async def get_db():
    async with async_session() as session:
        try:
            yield session
            await session.commit()
        except (SQLAlchemyError, DBAPIError):
            logger.error("Database session error, rolling back", exc_info=True)
            await session.rollback()
            raise
        finally:
            await session.close()


async def init_db():
    """Verify database connectivity.

    For SQLite (local dev without Docker), auto-creates all tables.
    For PostgreSQL, schema creation is handled by Alembic migrations.
    """
    if _is_sqlite:
        async with engine.begin() as conn:
            for table in Base.metadata.sorted_tables:
                try:
                    await conn.run_sync(table.create, checkfirst=True)
                except Exception:
                    logger.debug("Table %s already exists; skipping create", table.name)
        logger.info("SQLite dev database initialised (tables auto-created)")
    else:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
