"""``_register_routers`` is frozen for the duration of the parallel run.

Every package that mounts a router by appending to ``app/main.py`` conflicts
with every other package that does the same, on a file none of them own, and
the conflict is discovered at merge time rather than while the work is fresh.
The April backlog demonstrated it: twelve PRs, twelve edits to ``main.py``.

So the routers are all mounted up front — including empty skeletons for
modules that have not been built yet — and this test fails if that set
changes. A package adds routes to its own module's router, which is already
mounted; it does not touch ``main.py``.

If this test fails and you did mean to change the registrations, you are
changing shared ground for every package in flight. Take it to the
coordinator, then update FROZEN_REGISTRATIONS in the same commit.
"""

from __future__ import annotations

import ast
import pathlib

MAIN = pathlib.Path(__file__).resolve().parents[2] / "app" / "main.py"

FROZEN_REGISTRATIONS = [
    "<no prefix> -> realtime",
    "f'{prefix}' -> audiobooks-ws",
    "f'{prefix}' -> dictation-ws",
    "f'{prefix}/activity' -> activity",
    "f'{prefix}/admin' -> admin",
    "f'{prefix}/ads' -> advertising",
    "f'{prefix}/agents' -> agents",
    "f'{prefix}/analytics' -> analytics",
    "f'{prefix}/audiobooks' -> audiobooks",
    "f'{prefix}/audiobooks' -> audiobooks",
    "f'{prefix}/audiobooks' -> audiobooks",
    "f'{prefix}/audiobooks/projects' -> audiobooks",
    "f'{prefix}/audiobooks/projects' -> audiobooks",
    "f'{prefix}/audiobooks/projects' -> audiobooks",
    "f'{prefix}/auth' -> auth",
    "f'{prefix}/billing' -> billing",
    "f'{prefix}/bulk' -> bulk-ops",
    "f'{prefix}/competitors' -> competitors",
    "f'{prefix}/dashboard' -> dashboard",
    "f'{prefix}/dictation' -> dictation",
    "f'{prefix}/forecast' -> forecast",
    "f'{prefix}/knowledge' -> knowledge",
    "f'{prefix}/llm' -> llm",
    "f'{prefix}/market' -> market",
    "f'{prefix}/marketing' -> marketing",
    "f'{prefix}/notifications' -> notifications",
    "f'{prefix}/orgs' -> organization",
    "f'{prefix}/pen-names' -> pen-names",
    "f'{prefix}/pipelines' -> pipelines",
    "f'{prefix}/preferences' -> preferences",
    "f'{prefix}/privacy' -> privacy",
    "f'{prefix}/product-page' -> product-page",
    "f'{prefix}/projects' -> projects",
    "f'{prefix}/proof-orders' -> proof-orders",
    "f'{prefix}/public/reviews' -> reviews-public",
    "f'{prefix}/publishing' -> publishing",
    "f'{prefix}/reviews' -> reviews",
    "f'{prefix}/royalties' -> royalties",
    "f'{prefix}/search' -> search",
    "f'{prefix}/series' -> series-analytics",
    "f'{prefix}/settings' -> settings",
    "f'{prefix}/storage' -> storage",
    "f'{prefix}/style-profiles' -> style",
    "f'{prefix}/tax' -> tax",
    "f'{prefix}/team' -> team",
    "f'{prefix}/webhooks' -> webhooks",
    "prefix -> audience",
    "prefix -> chrome-extension",
    "prefix -> covers",
    "prefix -> kdp-validation",
    "prefix -> portfolio",
    "prefix -> pricing",
    "prefix -> publishing",
    "prefix -> seasonal",
    "prefix -> specialty-childrens",
    "prefix -> specialty-coloring",
    "prefix -> specialty-comic",
    "prefix -> specialty-cookbook",
    "prefix -> specialty-photo",
    "prefix -> specialty-puzzles",
    "prefix -> specialty-shared",
    "prefix -> specialty-style-clone",
    "prefix -> users",
    "prefix -> writing",
]


def _registrations() -> list[str]:
    """Every ``include_router`` call in main.py, as "prefix -> tags"."""
    tree = ast.parse(MAIN.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "include_router":
            kw = {k.arg: k.value for k in node.keywords}
            prefix = ast.unparse(kw["prefix"]) if "prefix" in kw else "<no prefix>"
            tags = ast.literal_eval(kw["tags"]) if "tags" in kw else []
            found.append(f"{prefix} -> {','.join(tags)}")
    return sorted(found)


def test_router_registrations_are_frozen():
    actual = _registrations()
    expected = sorted(FROZEN_REGISTRATIONS)

    added = [r for r in actual if r not in expected]
    removed = [r for r in expected if r not in actual]

    assert not added, (
        "app/main.py gained router registrations: "
        + ", ".join(added)
        + ". main.py is frozen for the parallel run — add routes to your own "
        "module's router, which is already mounted. If the mount is genuinely "
        "missing, that is a coordinator change."
    )
    assert not removed, (
        "app/main.py lost router registrations: "
        + ", ".join(removed)
        + ". Removing a mount unmounts a whole module's API."
    )


def test_every_mounted_module_exists():
    """A frozen mount that imports nothing would fail at startup, not here."""
    from app.main import create_app

    app = create_app()
    assert app is not None
