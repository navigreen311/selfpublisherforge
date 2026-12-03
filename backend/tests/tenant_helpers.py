"""Test helpers for the tenant guard (D-6). See app/core/tenant.py.

Two situations need these in tests, because the guard refuses tenant-table
queries that have no org context:

1. **A test that overrides ``get_current_user``.** The real dependency sets
   the org context; a ``lambda: {...}`` override does not, so every tenant
   query in the request then raises ``TenantContextMissingError``. Use::

       app.dependency_overrides[get_current_user] = as_tenant_user(mock_user)

   It must be an ``async`` callable: FastAPI runs a sync override in a worker
   thread with a *copy* of the context, so a context set there is lost.

2. **A test that calls a service directly** (no request at all). Use the
   ``tenant_ctx`` fixture (``with tenant_ctx(org_id): ...``) to act as one org,
   or mark the module with ``pytestmark = pytest.mark.usefixtures("tenant_bypass")``
   when the test is about service logic and passes explicit org ids anyway.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from app.core.tenant import set_current_org


def as_tenant_user(user: dict[str, Any] | Callable[[], Any]) -> Callable[[], Awaitable[Any]]:
    """An async ``get_current_user`` override that also sets the org context.

    ``user`` is the dict to return, or a (sync or async) callable producing it
    on every request -- pass ``lambda: mock_user`` when the test rebinds the
    name between requests.
    """

    async def _override() -> Any:
        value = user() if callable(user) else user
        if inspect.isawaitable(value):
            value = await value
        org_id = value.get("org_id") if isinstance(value, dict) else getattr(value, "org_id", None)
        if org_id:
            set_current_org(org_id)
        return value

    return _override


__all__ = ["as_tenant_user"]
