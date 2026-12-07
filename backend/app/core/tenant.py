"""Tenant isolation guard (decision D-6).

Every ``TenantScoped`` row (every ``TenantModel``, plus the few older
tables that carry the marker directly) belongs to one organization. Before this module,
isolation rested entirely on each query remembering ``.where(Model.org_id ==
current_user["org_id"])`` -- about 470 call sites, and the audits kept finding
the ones that forgot. This module adds a second, automatic layer underneath
those filters. The explicit filters stay: this is defence in depth, not a
replacement.

How it works
------------
* An **org context** lives in a ``ContextVar``. ``get_current_user`` (the one
  dependency every authenticated route goes through) sets it to the caller's
  organization, so it is scoped to that request's task.
* A ``do_orm_execute`` listener on every ``Session`` (installed by
  ``app.database``) then:

  - adds ``with_loader_criteria(TenantScoped, org_id == <context>)`` to every
    ORM ``SELECT`` -- joins, aliases (``include_aliases=True``) and the lazy /
    eager relationship loads issued from those rows included;
  - refuses an ORM-enabled ``UPDATE`` or ``DELETE`` statement against a tenant
    table unless its ``WHERE`` clause mentions that table's ``org_id``
    (``UnscopedTenantWriteError``). Unit-of-work flushes of objects the
    session already loaded are not statements and are not affected: those
    objects were loaded through the scoped ``SELECT``.

No context
----------
A ``SELECT`` that touches a tenant table with **no** org context and **no**
bypass raises ``TenantContextMissingError`` instead of returning every
organization's rows. Fail closed: code that legitimately runs outside a
request (Celery tasks, startup, scripts, seeders, platform-admin views) must
say so with :func:`tenant_bypass` -- explicit, named and logged -- or narrow
itself to one organization with :func:`tenant_context`.

Queries that touch no tenant table (``users``, ``organizations``, raw
``text()`` SQL, ...) are never affected, which is why login works without an
org: ``User`` is a plain ``BaseModel``, not a ``TenantModel``.

What counts as a tenant table
-----------------------------
Exactly the subclasses of ``app.database.TenantScoped``: every
``TenantModel``, plus older org-owned tables whose columns do not match
``TenantModel`` (no ``updated_at``/``deleted_at``, or ``org_id`` as the
primary key) and carry the marker directly.

A mapped table with an ``org_id`` column that is NOT scoped must be named in
:data:`UNSCOPED_ORG_TABLES` with the reason (Q-01). A test introspects the
registry, so a new table cannot silently escape the guard.

Nesting
-------
The innermost context manager wins: ``tenant_bypass`` inside a request crosses
orgs for its block only; ``tenant_context(org)`` inside a bypass narrows back
to one org for its block.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Tables with an org_id that the guard deliberately does NOT scope (Q-01).
# Keyed by table name. tests/unit/test_q01_tenant_coverage.py asserts that
# every mapped class with an org_id column is TenantScoped or listed here,
# and that every entry here still names a real, unscoped table.
# ---------------------------------------------------------------------------
_SHARED_CATALOGUE = (
    "nullable org_id: a NULL row is the shared catalogue every org reads "
    "(readers filter org_id == :org OR org_id IS NULL); scoping would hide it"
)

UNSCOPED_ORG_TABLES: dict[str, str] = {
    "users": (
        "User: login, token refresh, password reset and principal resolution "
        "look a user up before any org context exists"
    ),
    "platform_audit_log": (
        "PlatformAuditLog: written across orgs by the platform (org_id is "
        "nullable for platform-level actions); readers filter explicitly"
    ),
    "platform_events": (
        "PlatformEvent: an outbox written for every org and drained across "
        "orgs by the platform dispatcher; readers filter explicitly"
    ),
    "competitor_books": "CompetitorBook: " + _SHARED_CATALOGUE,
    "market_categories": "MarketCategory: " + _SHARED_CATALOGUE,
    "market_keywords": "MarketKeyword: " + _SHARED_CATALOGUE,
    "market_snapshots": "MarketSnapshot: " + _SHARED_CATALOGUE,
    "dictation_commands": (
        "DictationCommand: system commands (is_system, org_id NULL) are "
        "visible to every org; readers filter is_system OR org_id == :org"
    ),
}


class TenantGuardError(RuntimeError):
    """Base class for refusals raised by the tenant guard."""


class TenantContextMissingError(TenantGuardError):
    """A tenant table was queried with no org context and no bypass."""


class UnscopedTenantWriteError(TenantGuardError):
    """An UPDATE/DELETE statement on a tenant table had no org_id criterion."""


@dataclass(frozen=True, slots=True)
class _TenantState:
    org_id: uuid.UUID | None = None
    bypass_reason: str | None = None


_EMPTY = _TenantState()
_state: ContextVar[_TenantState] = ContextVar("spf_tenant_state", default=_EMPTY)


# ---------------------------------------------------------------------------
# Reading the context
# ---------------------------------------------------------------------------


def get_current_org() -> uuid.UUID | None:
    """The organization the current task is scoped to, or None."""
    return _state.get().org_id


def get_bypass_reason() -> str | None:
    """The reason of the innermost active ``tenant_bypass``, or None."""
    return _state.get().bypass_reason


def is_bypassed() -> bool:
    return _state.get().bypass_reason is not None


# ---------------------------------------------------------------------------
# Setting the context
# ---------------------------------------------------------------------------


def _coerce_org(org_id: Any) -> uuid.UUID:
    if isinstance(org_id, uuid.UUID):
        return org_id
    if org_id is None or org_id == "":
        raise ValueError("tenant context requires an org_id")
    return uuid.UUID(str(org_id))


def set_current_org(org_id: Any) -> Token[_TenantState]:
    """Scope the current task to ``org_id`` until reset (or the task ends).

    Used by ``get_current_user``: the request task ends with the request, so
    the context needs no explicit reset there. Anything else should prefer the
    :func:`tenant_context` context manager.
    """
    return _state.set(_TenantState(org_id=_coerce_org(org_id), bypass_reason=None))


def reset_tenant_state(token: Token[_TenantState]) -> None:
    _state.reset(token)


def clear_tenant_state() -> Token[_TenantState]:
    """Start from no context and no bypass (request entry, test isolation)."""
    return _state.set(_EMPTY)


@contextmanager
def tenant_context(org_id: Any) -> Iterator[uuid.UUID]:
    """Scope a block to one organization (workers acting for one org, tests)."""
    org = _coerce_org(org_id)
    token = _state.set(_TenantState(org_id=org, bypass_reason=None))
    try:
        yield org
    finally:
        _state.reset(token)


def _log_bypass(reason: str, current: _TenantState) -> None:
    logger.info(
        "tenant_bypass: %s",
        reason,
        extra={"tenant_bypass_reason": reason, "org_id": str(current.org_id) if current.org_id else None},
    )


def enter_bypass(reason: str) -> Token[_TenantState]:
    """Non-context-manager form of :func:`tenant_bypass` (signal handlers).

    Returns the token to pass to :func:`reset_tenant_state`.
    """
    if not reason or not reason.strip():
        raise ValueError("tenant_bypass requires a non-empty reason")
    current = _state.get()
    _log_bypass(reason, current)
    return _state.set(_TenantState(org_id=current.org_id, bypass_reason=reason))


@contextmanager
def tenant_bypass(reason: str) -> Iterator[None]:
    """Let a block query tenant tables across every organization.

    For code that legitimately crosses orgs: platform-admin views, Celery
    tasks and beat sweeps, startup, scripts, seeders, public endpoints that
    resolve the org themselves (a token, a slug). ``reason`` is mandatory and
    is logged on entry, so every bypass leaves a trace naming its call site's
    purpose. Explicit per-query org filters inside the block still apply.
    """
    token = enter_bypass(reason)
    try:
        yield
    finally:
        _state.reset(token)


class TenantContextMiddleware:
    """Pure ASGI middleware: every request/websocket starts with a clean slate.

    No org context and no bypass on entry, whatever the calling context held
    (a test body inside ``tenant_bypass``, a server that reuses a task), and
    the previous state is restored on exit. ``get_current_user`` then sets the
    org for the request. Pure ASGI rather than ``BaseHTTPMiddleware`` so the
    reset happens in the same task that runs the endpoint.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        token = _state.set(_EMPTY)
        try:
            await self.app(scope, receive, send)
        finally:
            _state.reset(token)


# ---------------------------------------------------------------------------
# The guard itself (installed on Session by app.database)
# ---------------------------------------------------------------------------


def _tenant_tables() -> dict[Any, Any]:
    """Map each tenant ``Table`` to its mapped class (computed lazily)."""
    from app.database import TenantScoped

    found: dict[Any, Any] = {}
    stack = list(TenantScoped.__subclasses__())
    while stack:
        cls = stack.pop()
        stack.extend(cls.__subclasses__())
        table = getattr(cls, "__table__", None)
        if table is not None:
            found[table] = cls
    return found


_TENANT_TABLES_CACHE: dict[Any, Any] | None = None
_TENANT_CLASS_COUNT = -1


def tenant_tables() -> dict[Any, Any]:
    """Tenant tables, recomputed when a new TenantScoped subclass appears."""
    global _TENANT_TABLES_CACHE, _TENANT_CLASS_COUNT
    from app.database import TenantScoped

    count = _count_subclasses(TenantScoped)
    if _TENANT_TABLES_CACHE is None or count != _TENANT_CLASS_COUNT:
        _TENANT_TABLES_CACHE = _tenant_tables()
        _TENANT_CLASS_COUNT = count
    return _TENANT_TABLES_CACHE


def _count_subclasses(cls: type) -> int:
    total = 0
    stack = list(cls.__subclasses__())
    while stack:
        sub = stack.pop()
        total += 1
        stack.extend(sub.__subclasses__())
    return total


def _base_table(obj: Any) -> Any:
    """Unwrap aliases/annotations to the underlying Table, if any."""
    from sqlalchemy.sql.schema import Table

    seen = 0
    while obj is not None and seen < 10:
        if isinstance(obj, Table):
            return obj
        nxt = getattr(obj, "element", None)
        if nxt is None or nxt is obj:
            nxt = getattr(obj, "original", None)
            if nxt is None or nxt is obj:
                return None
        obj = nxt
        seen += 1
    return None


def statement_tenant_tables(statement: Any) -> set[Any]:
    """Every tenant table referenced anywhere in ``statement``."""
    from sqlalchemy.sql import visitors
    from sqlalchemy.sql.schema import Column, Table

    tables = tenant_tables()
    hit: set[Any] = set()
    for node in visitors.iterate(statement):
        candidate: Any = None
        if isinstance(node, Table):
            candidate = node
        elif isinstance(node, Column):
            candidate = node.table
        else:
            candidate = _base_table(node)
        if candidate is not None and candidate in tables:
            hit.add(candidate)
    return hit


def _where_mentions_org(statement: Any, table: Any) -> bool:
    """True if the statement's WHERE references ``table.org_id``."""
    from sqlalchemy.sql import visitors
    from sqlalchemy.sql.schema import Column

    where = getattr(statement, "whereclause", None)
    if where is None:
        return False
    if "org_id" not in table.c:
        return False
    for node in visitors.iterate(where):
        # ORM statements carry annotated copies of the table, so compare by
        # the underlying table, not identity.
        if isinstance(node, Column) and node.name == "org_id" and _base_table(node.table) == table:
            return True
    return False


def _dml_target_table(statement: Any) -> Any:
    target = getattr(statement, "table", None)
    return _base_table(target)


def guard_orm_execute(execute_state: Any) -> None:
    """``do_orm_execute`` hook: scope SELECTs, refuse unscoped UPDATE/DELETE."""
    from sqlalchemy.orm import with_loader_criteria

    from app.database import TenantScoped

    state = _state.get()

    if execute_state.is_select:
        # Column refreshes and relationship loads inherit the criteria from
        # the query that loaded their parent rows.
        if execute_state.is_column_load or execute_state.is_relationship_load:
            return
        if state.bypass_reason is not None:
            return
        if not statement_tenant_tables(execute_state.statement):
            return
        org_id = state.org_id
        if org_id is None:
            names = sorted(t.name for t in statement_tenant_tables(execute_state.statement))
            raise TenantContextMissingError(
                "Query on tenant table(s) "
                + ", ".join(names)
                + " with no org context. Run it inside a request, or wrap it in "
                "tenant_context(org_id) / tenant_bypass(reason)."
            )
        execute_state.statement = execute_state.statement.options(
            with_loader_criteria(
                TenantScoped,
                lambda cls: cls.org_id == org_id,
                include_aliases=True,
            )
        )
        return

    if execute_state.is_update or execute_state.is_delete:
        if state.bypass_reason is not None:
            return
        table = _dml_target_table(execute_state.statement)
        if table is None or table not in tenant_tables():
            return
        if not _where_mentions_org(execute_state.statement, table):
            verb = "UPDATE" if execute_state.is_update else "DELETE"
            raise UnscopedTenantWriteError(
                f"{verb} on tenant table {table.name} without an org_id criterion. "
                f"Add .where({tenant_tables()[table].__name__}.org_id == org_id), "
                "or run it inside tenant_bypass(reason)."
            )


__all__ = [
    "UNSCOPED_ORG_TABLES",
    "TenantContextMiddleware",
    "TenantContextMissingError",
    "TenantGuardError",
    "UnscopedTenantWriteError",
    "clear_tenant_state",
    "enter_bypass",
    "get_bypass_reason",
    "get_current_org",
    "guard_orm_execute",
    "is_bypassed",
    "reset_tenant_state",
    "set_current_org",
    "statement_tenant_tables",
    "tenant_bypass",
    "tenant_context",
    "tenant_tables",
]
