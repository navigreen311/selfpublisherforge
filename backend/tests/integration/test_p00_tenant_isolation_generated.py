"""Generated tenant-isolation test (P-00, T-002).

Walks every mounted API route that takes a path parameter, seeds one row per
table in org A, fills the route's path with org A's ids, and calls it:

1. as **org B** first -- must get 404 (403 is accepted where the path names
   an organization or the route is platform-admin); a 2xx is a cross-tenant
   leak and fails the test;
2. then as **org A** -- the route only counts as *covered* if org A's own
   request got past the lookup (not 401/403/404/405/422). Otherwise org B's
   404 proves nothing (the fixture row was not what the route looks up), and
   the route is reported as skipped with that reason.

Routes that cannot be exercised this way are listed in ``SKIPPED_BY_DESIGN``
with a reason, or skipped automatically with the reason recorded (path
parameter that is not an id, request body or query validation that rejects
both orgs before the lookup, no seedable table for the parameter). The test
asserts a floor on the number of covered routes so the coverage cannot
silently decay to zero, and prints the full breakdown with ``-s``.

Fails on main: rows created for org A are readable by org B on routes that
rely on a missing explicit filter would show up here, and the fixtures used
(``tenant_bypass``) do not exist there.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import enum
import re
import socket
import uuid
from collections import Counter
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.routing import APIRoute

from app.core.tenant import tenant_bypass
from app.database import Base

# Covered routes must not fall below this. Raise it as coverage grows.
MIN_COVERED_ROUTES = 200

# Routes that are deliberately not checked, with the reason. Keys are
# "METHOD /path" exactly as mounted.
SKIPPED_BY_DESIGN: dict[str, str] = {
    "POST /api/v1/covers/ab-tests/{test_id}/vote": "public by design: the unguessable test id is the capability",
}

# Routes where org B gets a 2xx for org A's id WITHOUT reading or writing any
# org A data (checked: the body carries no org A id and the row is
# unchanged). Not leaks, but not the 404 they should be. Each needs a reason.
_AGGREGATE = "aggregates org-scoped rows for a book id; an id outside the org yields an empty result, not 404"
_GUARDED_200 = "lookup is scoped (TenantModel + explicit filter) but the route answers 200 when nothing matched"
_MOCK = "mock endpoint that never touches the database (P-06 replaces it with real webhooks)"
KNOWN_NON_404: dict[str, str] = {
    "GET /api/v1/analytics/books/{book_id}/performance": _AGGREGATE,
    "GET /api/v1/audience/also-bought/{book_id}": _AGGREGATE,
    "GET /api/v1/audience/personas/{book_id}": _AGGREGATE,
    "GET /api/v1/covers/book/{book_id}": _AGGREGATE,
    "GET /api/v1/pricing/competitors/{book_id}": _AGGREGATE,
    "GET /api/v1/product-page/scores/{book_id}": _AGGREGATE,
    "GET /api/v1/reviews/book/{book_id}": _AGGREGATE,
    "GET /api/v1/reviews/reputation/{book_id}": _AGGREGATE,
    "GET /api/v1/reviews/sentiment/{book_id}": _AGGREGATE,
    "GET /api/v1/reviews/velocity/{book_id}": _AGGREGATE,
    "GET /api/v1/market/categories/{category_id}/analysis": "market categories are a shared catalog (nullable org_id)",
    "GET /api/v1/market/categories/{category_id}/metrics": "market categories are a shared catalog (nullable org_id)",
    "GET /api/v1/specialty/batch/{job_id}/status": "the guard scopes the lookup; the route returns 200 with an error body",
    "PATCH /api/v1/competitors/alerts/{alert_id}": _GUARDED_200,
    "DELETE /api/v1/competitors/alerts/{alert_id}": _GUARDED_200,
    "PATCH /api/v1/reviews/alerts/{alert_id}": _GUARDED_200,
    "DELETE /api/v1/reviews/alerts/{alert_id}": _GUARDED_200,
    "PATCH /api/v1/reviews/{review_id}": _GUARDED_200,
    "POST /api/v1/ads/campaigns/{campaign_id}/optimize-bids": _GUARDED_200,
    "POST /api/v1/marketing/arc-campaigns/{campaign_id}/send-reminder": _GUARDED_200,
    "POST /api/v1/reviews/arc-campaigns/{campaign_id}/send-reminder": _GUARDED_200,
    "PATCH /api/v1/settings/webhooks/{webhook_id}": _MOCK,
    "POST /api/v1/settings/webhooks/{webhook_id}/test": _MOCK,
    "DELETE /api/v1/settings/webhooks/{webhook_id}": _MOCK,
}

# Path parameters that are not row ids.
NON_ID_PARAMS = {"book_type", "genre", "flag_key", "segment_index", "provider"}

# Parameters whose table cannot be inferred from the name/path.
PARAM_TABLE_OVERRIDES: dict[str, str] = {
    "org_id": "organizations",
    "user_id": "users",
    "session_id": "user_sessions",
    "key_id": "api_keys",
    "char_id": "comic_characters",
    "pron_id": "audiobook_pronunciations",
}


def _flat_routes(routes, prefix: str = ""):
    for r in routes:
        if isinstance(r, APIRoute):
            yield prefix + r.path, r
        elif hasattr(r, "original_router"):
            yield from _flat_routes(r.original_router.routes, prefix + r.include_context.prefix)


def _norm(s: str) -> str:
    return s.replace("-", "_").lower()


def _plurals(word: str) -> set[str]:
    out = {word + "s", word + "es", word}
    if word.endswith("y"):
        out.add(word[:-1] + "ies")
    return out


def _resolve_table(param: str, path: str, endpoint_module: str, tables: dict[str, sa.Table]) -> str | None:
    """Pick the table a path parameter most plausibly refers to."""
    if param in PARAM_TABLE_OVERRIDES:
        return PARAM_TABLE_OVERRIDES[param]
    if not param.endswith("_id"):
        return None
    singular = param[:-3]
    segments = [_norm(s) for s in path.split("/") if s and not s.startswith("{")]
    before = path.split("{" + param)[0].rstrip("/").split("/")
    seg = _norm(before[-1]) if before and not before[-1].startswith("{") else ""
    parent_params = re.findall(r"\{(\w+)_id\}", path.split("{" + param)[0])
    parent = parent_params[-1] if parent_params else ""
    module = endpoint_module.split(".")[2] if endpoint_module.startswith("app.modules.") else ""

    def score(name: str) -> int:
        s = 0
        if name in _plurals(singular):
            s += 50
        if seg and name == seg:
            s += 40
        if parent and seg and name == f"{parent}_{seg}":
            s += 60
        if parent and name in {f"{parent}_{p}" for p in _plurals(singular)}:
            s += 60
        if any(name.endswith("_" + p) for p in _plurals(singular)):
            s += 20
        if module and module.rstrip("s") in name:
            s += 10
        if any(seg_ in name for seg_ in segments[-3:]):
            s += 5
        return s

    best = max(tables, key=score)
    return best if score(best) >= 20 else None


class _Seeder:
    """Insert one synthetic row per table for org A, reusing parents."""

    def __init__(self, conn_values: dict[str, Any], tables: dict[str, sa.Table]):
        self.rows: dict[str, dict[str, Any]] = dict(conn_values)
        self.tables = tables
        self.pending: list[tuple[sa.Table, dict[str, Any]]] = []
        self.failed: dict[str, str] = {}

    def value_for(self, col: sa.Column, table: sa.Table, depth: int) -> Any:
        if col.name == "org_id":
            return self.rows["organizations"]["id"]
        for fk in col.foreign_keys:
            ref = fk.column.table.name
            if ref == table.name:
                return None
            parent = self.ensure(ref, depth + 1)
            return parent[fk.column.name] if parent else None
        if col.nullable or col.server_default is not None or col.default is not None:
            return sa.null() if False else None
        t = col.type
        if isinstance(t, sa.Enum):
            return t.enums[0] if t.enums else "x"
        if isinstance(t, sa.Boolean):
            return False
        if isinstance(t, sa.Integer):
            return 1
        if isinstance(t, sa.Numeric | sa.Float):
            return 1
        if isinstance(t, sa.DateTime):
            return dt.datetime.now(dt.UTC)
        if isinstance(t, sa.Date):
            return dt.date.today()
        if isinstance(t, sa.Uuid):
            return uuid.uuid4()
        if isinstance(t, sa.JSON):
            return {}
        if isinstance(t, sa.ARRAY):
            return []
        if isinstance(t, sa.LargeBinary):
            return b""
        if isinstance(t, sa.String):
            n = getattr(t, "length", None) or 20
            return "x" * min(n, 8)
        return "x"

    def ensure(self, name: str, depth: int = 0) -> dict[str, Any] | None:
        if name in self.rows:
            return self.rows[name]
        if name in self.failed or depth > 6 or name not in self.tables:
            return None
        table = self.tables[name]
        values: dict[str, Any] = {}
        self.rows[name] = values  # cycle guard
        for col in table.columns:
            if col.primary_key and isinstance(col.type, sa.Uuid):
                values[col.name] = uuid.uuid4()
                continue
            v = self.value_for(col, table, depth)
            if v is not None:
                if isinstance(v, enum.Enum):
                    v = v.value
                values[col.name] = v
            elif not col.nullable and col.server_default is None and col.default is None and not col.primary_key:
                self.failed[name] = f"cannot fill {col.name}"
                del self.rows[name]
                return None
        # Python-side defaults the ORM would have applied.
        for col in table.columns:
            if col.name not in values and col.default is not None and getattr(col.default, "is_scalar", False):
                values[col.name] = col.default.arg
            if col.name not in values and col.default is not None and getattr(col.default, "is_callable", False):
                # A context-dependent default raises here; the DB default applies.
                with contextlib.suppress(Exception):
                    values[col.name] = col.default.arg(None)
        self.pending.append((table, values))
        return values


@pytest.fixture
def _no_network(monkeypatch):
    """Routes may call LLMs, S3, Stripe... none of that may leave the machine."""

    def refuse(*args, **kwargs):
        raise OSError("network disabled in the isolation test")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)

    from celery.app.task import Task

    class _FakeResult:
        id = "isolation-test"

    monkeypatch.setattr(Task, "apply_async", lambda self, *a, **k: _FakeResult())
    monkeypatch.setattr(Task, "delay", lambda self, *a, **k: _FakeResult())


async def test_org_b_cannot_reach_org_a_rows_on_any_route(db_session, org_a, org_b, _no_network):
    from httpx import ASGITransport, AsyncClient

    from app.database import get_db
    from app.main import create_app

    app = create_app()

    async def _db():
        try:
            yield db_session
            await db_session.commit()
        except Exception:
            await db_session.rollback()
            raise

    app.dependency_overrides[get_db] = _db
    # Server errors become 500 responses (as in production), not test crashes.
    client = AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")
    tables = {t.name: t for t in Base.metadata.sorted_tables}

    # Both orgs on the top tier, so tier gates never answer before the lookup.
    from app.models.organization import Organization

    with tenant_bypass("isolation test: seeding org A"):
        await db_session.execute(
            sa.update(Organization)
            .where(Organization.id.in_([org_a.org_id, org_b.org_id]))
            .values(plan_tier="enterprise")
        )
        await db_session.commit()

        from app.models.user import User, UserSession

        # Rows a route may legitimately delete or revoke when org A calls it:
        # a second member and a second session, never the token's own.
        member = User(
            id=uuid.uuid4(),
            org_id=org_a.org_id,
            email="member@org-a.test",
            password_hash="x",
            name="Member",
            role="editor",
            is_active=True,
        )
        db_session.add(member)
        await db_session.flush()
        spare = UserSession(
            id=uuid.uuid4(), user_id=org_a.user_id, expires_at=dt.datetime.now(dt.UTC) + dt.timedelta(days=1)
        )
        db_session.add(spare)
        await db_session.flush()
        seeder = _Seeder(
            {
                "organizations": {"id": org_a.org_id},
                "users": {"id": member.id},
                "user_sessions": {"id": spare.id},
            },
            tables,
        )

        plan: list[tuple[str, str, dict[str, str], dict[str, str]]] = []
        skipped: dict[str, str] = {}
        for path, route in _flat_routes(app.routes):
            params = re.findall(r"\{(\w+)(?::\w+)?\}", path)
            if not params:
                continue
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                key = f"{method} {path}"
                if key in SKIPPED_BY_DESIGN:
                    skipped[key] = SKIPPED_BY_DESIGN[key]
                    continue
                if "/admin/" in path:
                    skipped[key] = "platform-admin route: cross-org by design (require_platform_admin)"
                    continue
                values: dict[str, str] = {}
                targets: dict[str, str] = {}
                reason = None
                for p in params:
                    if p in NON_ID_PARAMS:
                        reason = f"path parameter {p!r} is not a row id"
                        break
                    table = _resolve_table(p, path, route.endpoint.__module__, tables)
                    if table is None:
                        reason = f"no table inferred for {p!r}"
                        break
                    row = seeder.ensure(table)
                    if row is None or "id" not in row:
                        reason = f"could not seed {table!r} ({seeder.failed.get(table, 'no id column')})"
                        break
                    values[p] = str(row["id"])
                    targets[p] = table
                if reason:
                    skipped[key] = reason
                    continue
                plan.append((key, method, targets, values | {"__path__": path}))

        # Insert in dependency order (parents first).
        order = {t.name: i for i, t in enumerate(Base.metadata.sorted_tables)}
        for table, values in sorted(seeder.pending, key=lambda tv: order[tv[0].name]):
            try:
                async with db_session.begin_nested():
                    await db_session.execute(sa.insert(table).values(**values))
            except Exception as exc:  # record and skip the routes that needed it
                seeder.failed[table.name] = f"insert failed: {type(exc).__name__}"
        await db_session.commit()

    # Reads first, then writes, deletes last; anything addressed by the org
    # itself at the very end (DELETE /orgs/{org_id} would end org A's session).
    rank = {"GET": 0, "POST": 1, "PUT": 1, "PATCH": 1, "DELETE": 2}
    plan.sort(key=lambda item: ("{org_id}" in item[3]["__path__"], rank.get(item[1], 1), item[0]))

    covered: list[str] = []
    non_404: dict[str, str] = {}
    leaks: list[str] = []
    wrong_status: list[str] = []
    seeded_ids = {str(row["id"]) for name, row in seeder.rows.items() if "id" in row and name not in seeder.failed}

    async def snapshot(targets: dict[str, str], values: dict[str, str]) -> list[Any]:
        rows = []
        with tenant_bypass("isolation test: snapshot org A rows"):
            for p, table_name in targets.items():
                table = tables[table_name]
                row = (await db_session.execute(sa.select(table).where(table.c.id == uuid.UUID(values[p])))).first()
                rows.append(tuple(row) if row is not None else None)
        return rows

    for key, method, targets, values in plan:
        path = values.pop("__path__")
        url = path
        for p, v in values.items():
            url = re.sub(r"\{" + p + r"(?::\w+)?\}", v, url)
        kwargs: dict[str, Any] = {}
        if method in ("POST", "PUT", "PATCH"):
            kwargs["json"] = {}
        before = await snapshot(targets, values)
        b = await client.request(method, url, headers=org_b.headers, **kwargs)
        after = await snapshot(targets, values)
        if 200 <= b.status_code < 300:
            exposed = {i for i in seeded_ids if i in b.text} - set(values.values())
            if before != after:
                leaks.append(f"{key} -> org B got {b.status_code} and CHANGED org A's row")
            elif exposed:
                leaks.append(f"{key} -> org B got {b.status_code} exposing org A row ids {sorted(exposed)[:3]}")
            elif b.status_code == 201:
                leaks.append(f"{key} -> org B CREATED a row under org A's parent")
            elif key in KNOWN_NON_404:
                non_404[key] = KNOWN_NON_404[key]
            else:
                wrong_status.append(f"{key} -> org B got {b.status_code} (no org A data in the body, nothing changed)")
            continue
        a = await client.request(method, url, headers=org_a.headers, **kwargs)
        if a.status_code >= 500 and b.status_code >= 500:
            skipped[key] = f"server error for both orgs ({a.status_code})"
            continue
        if a.status_code in (401, 403, 404, 405, 422):
            reason = {
                404: "org A's own request also 404s (fixture row is not what the route looks up)",
                422: "request validation rejects both orgs before the lookup",
                405: "method not allowed",
            }.get(a.status_code, f"org A's own request got {a.status_code}")
            skipped[key] = reason
            continue
        org_path = "{org_id}" in path
        allowed = {403, 404} if org_path else {404}
        if b.status_code in allowed:
            covered.append(key)
        else:
            wrong_status.append(f"{key} -> org B got {b.status_code}, org A got {a.status_code}")

    await client.aclose()
    reasons = Counter(r.split(" (")[0] for r in skipped.values())
    total = len(covered) + len(non_404) + len(skipped) + len(leaks) + len(wrong_status)
    summary = (
        f"\n[isolation] (method, path) pairs with a path parameter: {total}"
        f"\n[isolation] covered (org B 404/403, org A reached the row): {len(covered)}"
        f"\n[isolation] known non-404, no org A data read or written (KNOWN_NON_404): {len(non_404)}"
        f"\n[isolation] skipped: {len(skipped)}"
        + "".join(f"\n    {n:4d}  {r}" for r, n in reasons.most_common())
        + f"\n[isolation] leaks: {len(leaks)}  wrong status: {len(wrong_status)}"
    )
    print(summary)  # noqa: T201  # the coverage report, visible with -s
    for line in leaks + wrong_status:
        print("   ", line)  # noqa: T201

    assert not leaks, "Cross-tenant reads/writes:\n" + "\n".join(leaks) + summary
    assert not wrong_status, "Org B should get 404:\n" + "\n".join(wrong_status) + summary
    assert len(covered) >= MIN_COVERED_ROUTES, summary
