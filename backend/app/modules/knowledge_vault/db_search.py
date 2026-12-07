"""Database full-text search for the Knowledge Vault (fallback for Elasticsearch).

Used automatically by ``KnowledgeService.full_text_search`` when Elasticsearch
is not configured or fails. Two paths, chosen by the session's dialect:

* **PostgreSQL** -- ``websearch_to_tsquery`` against a weighted tsvector of
  title (A) and content (B), ranked with ``ts_rank_cd``, snippets from
  ``ts_headline``. Migration ``043_slot_17`` creates a GIN expression index on
  exactly ``models.FTS_INDEX_SQL``; the query uses the identical expression,
  or the planner could not use the index.
* **Anything else** (the SQLite test suite, local dev) -- every query word must
  appear in the title or content (case-insensitive ``LIKE``), scored in Python
  (title hits weigh 3, content hits 1). Bounded to :data:`LIKE_CANDIDATE_CAP`
  candidate rows, so it is a correctness fallback, not a search engine.

Both paths filter by ``org_id`` explicitly (the tenant guard filters again)
and skip soft-deleted entries. Results carry the same hit shape as the
Elasticsearch path plus ``backend`` naming which one served them.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Select, String, and_, func, literal, literal_column, or_, select
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge_vault.models import FTS_INDEX_SQL, KnowledgeEntry

BACKEND_POSTGRES = "postgres"
BACKEND_LIKE = "sql_like"

# Same text as the GIN index (unqualified columns are fine: one table in FROM).
FTS_DOCUMENT_SQL = FTS_INDEX_SQL

LIKE_CANDIDATE_CAP = 1000
MAX_QUERY_TERMS = 10
SNIPPET_CHARS = 200

_TERM_SPLIT = re.compile(r"\s+")


def _dialect_name(db: AsyncSession) -> str:
    return db.get_bind().dialect.name


async def database_search(
    db: AsyncSession,
    org_id: UUID,
    query: str,
    tags: list[str] | None = None,
    source_type: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """Search the org's entries in the database. Returns ``{"hits", "total", "backend"}``."""
    if _dialect_name(db) == "postgresql":
        return await _postgres_search(db, org_id, query, tags, source_type, limit, offset)
    return await _like_search(db, org_id, query, tags, source_type, limit, offset)


def _base_filters(org_id: UUID, source_type: str | None) -> list[Any]:
    filters: list[Any] = [KnowledgeEntry.org_id == org_id, KnowledgeEntry.deleted_at.is_(None)]
    if source_type:
        filters.append(KnowledgeEntry.source_type == source_type)
    return filters


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def postgres_statements(
    org_id: UUID,
    query: str,
    tags: list[str] | None,
    source_type: str | None,
    limit: int,
    offset: int,
) -> tuple[Select[Any], Select[Any]]:
    """The page query (entry, rank, snippet) and its count query, for Postgres."""
    document: ColumnElement[Any] = literal_column(FTS_DOCUMENT_SQL)
    tsquery = func.websearch_to_tsquery(literal_column("'english'::regconfig"), query)
    filters = [*_base_filters(org_id, source_type), document.op("@@")(tsquery)]
    if tags:
        # Explicit && (not .overlap): the column type is swapped for a
        # JSON-backed one when the app is configured for SQLite.
        filters.append(KnowledgeEntry.tags.op("&&")(literal(list(tags), PG_ARRAY(String(100)))))
    where = and_(*filters)

    rank = func.ts_rank_cd(document, tsquery).label("rank")
    snippet = func.ts_headline(
        literal_column("'english'::regconfig"),
        KnowledgeEntry.content,
        tsquery,
        literal_column('\'MaxFragments=1, MaxWords=35, MinWords=15, StartSel="", StopSel=""\''),
    ).label("snippet")
    stmt = (
        select(KnowledgeEntry, rank, snippet)
        .where(where)
        .order_by(rank.desc(), KnowledgeEntry.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    count_stmt = select(func.count()).select_from(KnowledgeEntry).where(where)
    return stmt, count_stmt


async def _postgres_search(
    db: AsyncSession,
    org_id: UUID,
    query: str,
    tags: list[str] | None,
    source_type: str | None,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    stmt, count_stmt = postgres_statements(org_id, query, tags, source_type, limit, offset)
    rows = (await db.execute(stmt)).all()
    total = (await db.execute(count_stmt)).scalar() or 0

    hits = [
        {
            "id": str(entry.id),
            "title": entry.title,
            "content_snippet": snip or (entry.content or "")[:SNIPPET_CHARS],
            "source_type": entry.source_type,
            "tags": list(entry.tags or []),
            "score": float(score or 0.0),
            "credibility_score": entry.credibility_score,
            "created_at": _iso(entry.created_at),
        }
        for entry, score, snip in rows
    ]
    return {"hits": hits, "total": int(total), "backend": BACKEND_POSTGRES}


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _snippet(content: str, terms: list[str]) -> str:
    lowered = content.lower()
    positions = [p for p in (lowered.find(t) for t in terms) if p >= 0]
    if not positions:
        return content[:SNIPPET_CHARS]
    start = max(min(positions) - SNIPPET_CHARS // 4, 0)
    return content[start : start + SNIPPET_CHARS]


async def _like_search(
    db: AsyncSession,
    org_id: UUID,
    query: str,
    tags: list[str] | None,
    source_type: str | None,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    terms = [t for t in _TERM_SPLIT.split(query.lower().strip()) if t][:MAX_QUERY_TERMS]
    if not terms:
        return {"hits": [], "total": 0, "backend": BACKEND_LIKE}

    filters = _base_filters(org_id, source_type)
    for term in terms:
        pattern = f"%{_escape_like(term)}%"
        filters.append(
            or_(
                func.lower(KnowledgeEntry.title).like(pattern, escape="\\"),
                func.lower(KnowledgeEntry.content).like(pattern, escape="\\"),
            )
        )
    stmt = (
        select(KnowledgeEntry)
        .where(and_(*filters))
        .order_by(KnowledgeEntry.created_at.desc())
        .limit(LIKE_CANDIDATE_CAP)
    )
    candidates = list((await db.execute(stmt)).scalars().all())

    # ARRAY is JSON-backed off Postgres, so the tag filter runs here.
    if tags:
        wanted = set(tags)
        candidates = [e for e in candidates if wanted.intersection(e.tags or [])]

    scored: list[tuple[float, KnowledgeEntry]] = []
    for entry in candidates:
        title = (entry.title or "").lower()
        content = (entry.content or "").lower()
        score = sum(3.0 * title.count(t) + content.count(t) for t in terms)
        scored.append((score, entry))
    scored.sort(key=lambda pair: pair[0], reverse=True)  # stable: newest first among ties

    page = scored[offset : offset + limit]
    hits = [
        {
            "id": str(entry.id),
            "title": entry.title,
            "content_snippet": _snippet(entry.content or "", terms),
            "source_type": entry.source_type,
            "tags": list(entry.tags or []),
            "score": score,
            "credibility_score": entry.credibility_score,
            "created_at": _iso(entry.created_at),
        }
        for score, entry in page
    ]
    return {"hits": hits, "total": len(scored), "backend": BACKEND_LIKE}
