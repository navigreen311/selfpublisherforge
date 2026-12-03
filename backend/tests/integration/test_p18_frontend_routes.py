"""P-18: every API call the competitors and marketing hooks make hits a mounted route.

Reads frontend/src/modules/{competitors,marketing}/hooks.ts, extracts each
``api.<method>(<path>)`` call, and checks the app mounts that method on that
path. On main this fails for GET /competitors/analyses, GET
/competitors/analyses/{id}, GET /competitors/gap-analysis/{id}, GET
/marketing/arc/{id}, POST /marketing/arc/{id}/recipients and POST
/marketing/arc/{id}/send-reminder (the frontend called them; nothing served them).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from app.main import create_app

REPO = Path(__file__).resolve().parents[3]
HOOK_FILES = {
    "competitors": REPO / "frontend" / "src" / "modules" / "competitors" / "hooks.ts",
    "marketing": REPO / "frontend" / "src" / "modules" / "marketing" / "hooks.ts",
}
PREFIXES = {"competitors": {"API_PREFIX": "/api/v1/competitors"}, "marketing": {}}

# api.get(`...`) / api.post<T>("...") -- the first argument only.
_CALL = re.compile(r"api\.(get|post|patch|put|delete)(?:<[^()]*>)?\(\s*([`\"])([^`\"]+)\2")
_TEMPLATE_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _flat_routes(routes, prefix: str = ""):
    for r in routes:
        if isinstance(r, APIRoute):
            yield prefix + r.path, r
        elif hasattr(r, "original_router"):
            yield from _flat_routes(r.original_router.routes, prefix + r.include_context.prefix)


def _route_patterns() -> list[tuple[str, re.Pattern[str]]]:
    app = create_app()
    out = []
    for path, route in _flat_routes(app.routes):
        rx = re.compile("^" + re.sub(r"\{[^/]+\}", "[^/]+", path) + "$")
        for method in route.methods:
            out.append((method, rx))
    return out


def _frontend_calls(module: str) -> list[tuple[str, str]]:
    source = HOOK_FILES[module].read_text(encoding="utf-8")
    calls = []
    for method, _q, raw in _CALL.findall(source):
        path = raw
        for name, value in PREFIXES[module].items():
            path = path.replace("${" + name + "}", value)
        path = _TEMPLATE_VAR.sub("X", path)
        calls.append((method.upper(), path))
    return calls


@pytest.mark.parametrize("module", sorted(HOOK_FILES))
def test_every_hook_call_hits_a_mounted_route(module):
    if not HOOK_FILES[module].exists():
        pytest.fail(f"{HOOK_FILES[module]} not found (the backend job checks out the whole repo)")
    calls = _frontend_calls(module)
    assert len(calls) >= 10, calls  # the regex still finds the calls
    routes = _route_patterns()
    missing = [f"{m} {p}" for m, p in calls if not any(m == rm and rx.match(p) for rm, rx in routes)]
    assert not missing, "frontend calls with no backend route:\n" + "\n".join(missing)
