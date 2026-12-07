"""Frontend/backend API contract check (P-00 report-only; enforced in CI since P-24).

Lists every ``/api/v1`` call the frontend makes (method + path) that matches
no operation in the backend's OpenAPI document. Such a call is a guaranteed
404/405 in production: the page renders, the request fails.

Usage (from the repository root)::

    python .github/scripts/contract_check.py            # report, exit 0
    python .github/scripts/contract_check.py --enforce  # exit 1 on a call not in KNOWN_DEAD

Frontend calls are found statically: ``api.get("/api/v1/...")`` style calls on
the shared axios instance (any ``.get/.post/.put/.patch/.delete`` whose first
argument is a string or template literal starting with ``/api/v1``), plus
``fetch(...)`` calls on such a literal (method unknown: matched against any).
Template expressions (``${id}``) match one path segment; query strings are
ignored. Test files are skipped.

Since P-24 a call whose template literal *starts* with a constant defined in
the same file (``const API_BASE = "/api/v1/..."`` then
``api.post(`${API_BASE}/${id}/x`)``) is resolved too: before that, every call
built that way was invisible to the check.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND_SRC = ROOT / "frontend" / "src"
BACKEND = ROOT / "backend"

CALL_RE = re.compile(r"\.(get|post|put|patch|delete)\s*(?:<[^()]*?>)?\s*\(\s*([`\"'])(/api/v1[^`\"']*)\2", re.S)
FETCH_RE = re.compile(r"fetch\s*\(\s*([`\"'])(?:\$\{[^}]*\})?(/api/v1[^`\"']*)\1")
# const NAME = "/api/v1/..." (a plain string: no interpolation in the value)
CONST_RE = re.compile(r"\bconst\s+([A-Za-z_]\w*)\s*=\s*([`\"'])(/api/v1[^`\"'$]*)\2")
CONST_CALL_RE = re.compile(r"\.(get|post|put|patch|delete)\s*(?:<[^()]*?>)?\s*\(\s*`\$\{([A-Za-z_]\w*)\}([^`]*)`", re.S)
CONST_FETCH_RE = re.compile(r"fetch\s*\(\s*`\$\{([A-Za-z_]\w*)\}([^`]*)`")
SKIP_PARTS = ("__tests__", "__mocks__", ".test.", ".spec.", "/e2e/", "test-utils")


# Calls already known to have no backend operation, each with who owns the
# fix. --enforce fails on any call NOT listed here, and on a listed entry that
# has started to match (so the list only shrinks). Added 2026-12-07 (P-24A),
# when the check learned to resolve `${CONST}/...` paths and found these four
# in specialty frontend code (also listed by P-24B in PR #62): features the
# frontend offers and the backend never had. Fix = remove the UI or build the
# route; then delete the entry.
KNOWN_DEAD: dict[tuple[str, str], str] = {
    ("GET", "/api/v1/specialty/childrens-books/{x}/validate-translation"): "specialty frontend (BilingualEditor)",
    ("POST", "/api/v1/specialty/childrens-books/{x}/sync-translations"): "specialty frontend (BilingualEditor)",
    ("POST", "/api/v1/specialty/childrens-books/{x}/fix-rhymes"): "specialty frontend (TextAnalysisPanel)",
    ("POST", "/api/v1/specialty/shared/review-feedback/analyze"): "specialty frontend (useAnalyzeFeedback)",
}


def backend_operations() -> set[tuple[str, str]]:
    os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    os.environ.setdefault("ENVIRONMENT", "test")
    sys.path.insert(0, str(BACKEND))
    warnings.filterwarnings("ignore")
    from app.main import create_app

    spec = create_app().openapi()
    ops = set()
    for path, item in spec["paths"].items():
        for method in item:
            if method in ("get", "post", "put", "patch", "delete"):
                ops.add((method.upper(), path))
    return ops


def _pattern(path: str) -> re.Pattern[str]:
    parts = []
    for seg in path.strip("/").split("/"):
        parts.append(r"[^/]+" if seg.startswith("{") else re.escape(seg))
    return re.compile("^/" + "/".join(parts) + "/?$")


def _normalise(raw: str) -> str:
    path = raw.split("?", 1)[0]
    path = re.sub(r"\$\{[^}]*\}", "{x}", path)
    return path if path == "/" else path.rstrip("/") or "/"


def frontend_calls() -> list[tuple[str, str, str]]:
    calls = []
    for file in FRONTEND_SRC.rglob("*"):
        if file.suffix not in (".ts", ".tsx") or any(p in file.as_posix() for p in SKIP_PARTS):
            continue
        text = file.read_text(encoding="utf-8", errors="replace")
        rel = file.relative_to(ROOT).as_posix()
        for m in CALL_RE.finditer(text):
            calls.append((m.group(1).upper(), _normalise(m.group(3)), rel))
        for m in FETCH_RE.finditer(text):
            calls.append(("ANY", _normalise(m.group(2)), rel))
        consts = {m.group(1): m.group(3) for m in CONST_RE.finditer(text)}
        for m in CONST_CALL_RE.finditer(text):
            if m.group(2) in consts:
                calls.append((m.group(1).upper(), _normalise(consts[m.group(2)] + m.group(3)), rel))
        for m in CONST_FETCH_RE.finditer(text):
            if m.group(1) in consts:
                calls.append(("ANY", _normalise(consts[m.group(1)] + m.group(2)), rel))
    return calls


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--enforce", action="store_true", help="exit 1 when any call has no backend match")
    args = parser.parse_args()

    ops = backend_operations()
    compiled = [(method, _pattern(path), path) for method, path in ops]
    calls = frontend_calls()

    def segments_match(frontend: str, backend: str) -> bool:
        # A frontend ${...} segment can hold any value, so it matches any
        # backend segment, literal or parameter (``${action}`` -> "export").
        f, b = frontend.strip("/").split("/"), backend.strip("/").split("/")
        return len(f) == len(b) and all(fs == "{x}" or bs.startswith("{") or fs == bs for fs, bs in zip(f, b, strict=True))

    def matches(method: str, path: str) -> bool:
        probe = re.sub(r"\{x\}", "x", path)
        if any((method in ("ANY", m)) and rx.match(probe) for m, rx, _ in compiled):
            return True
        return "{x}" in path and any(
            (method in ("ANY", m)) and segments_match(path, backend) for m, _, backend in compiled
        )

    missing: dict[tuple[str, str], list[str]] = {}
    for method, path, where in calls:
        if not matches(method, path):
            missing.setdefault((method, path), []).append(where)

    print(f"backend operations: {len(ops)}")
    print(f"frontend /api/v1 call sites: {len(calls)} ({len({(m, p) for m, p, _ in calls})} distinct method+path)")
    print(f"frontend calls with NO backend operation: {len(missing)}")
    for (method, path), where in sorted(missing.items()):
        files = sorted(set(where))
        more = f" (+{len(files) - 2} more)" if len(files) > 2 else ""
        print(f"  {method:6} {path}    <- {', '.join(files[:2])}{more}")

    known = {key for key in missing if key in KNOWN_DEAD}
    new = sorted(set(missing) - known)
    stale = sorted(set(KNOWN_DEAD) - set(missing))
    if known:
        print(f"known (KNOWN_DEAD, listed with an owner): {len(known)}")
    if stale:
        print("KNOWN_DEAD entries that now match a backend operation (remove them):")
        for method, path in stale:
            print(f"  {method:6} {path}")
    if new:
        print(f"NEW frontend calls with no backend operation: {len(new)}")

    if args.enforce and (new or stale):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
