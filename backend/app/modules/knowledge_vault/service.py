"""Knowledge Vault business logic: CRUD, search delegation, import, AI ops."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, delete, select
from sqlalchemy import func as sa_func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge_vault import importer
from app.modules.knowledge_vault.db_search import database_search
from app.modules.knowledge_vault.models import KnowledgeAttachment, KnowledgeEntry, KnowledgeIndexOutbox
from app.modules.knowledge_vault.schemas import (
    CreateEntryRequest,
    UpdateEntryRequest,
)
from app.modules.knowledge_vault.search import SEARCH_UNAVAILABLE_ERRORS, KnowledgeSearchService

logger = logging.getLogger(__name__)

# Errors from an index/delete call that mean "do it later" rather than "fail
# the write": ES unavailable, plus ValueError (bad document) as before.
_INDEX_ERRORS: tuple[type[BaseException], ...] = (*SEARCH_UNAVAILABLE_ERRORS, ValueError)

OP_INDEX = "index"
OP_DELETE = "delete"

# Opportunistic drain sizes: a successful ES write or search proves ES is up,
# so it also retries a few queued items (beat-free retry; the Celery task
# knowledge_vault.reindex_pending drains the rest).
DRAIN_ON_WRITE = 25
DRAIN_ON_SEARCH = 10
RETRY_BASE_SECONDS = 30
RETRY_MAX_SECONDS = 3600


def _retry_delay(attempts: int) -> timedelta:
    return timedelta(seconds=min(RETRY_BASE_SECONDS * 2 ** max(attempts - 1, 0), RETRY_MAX_SECONDS))


class KnowledgeService:
    """Encapsulates all Knowledge Vault operations."""

    def __init__(self, db: AsyncSession, search: KnowledgeSearchService | None = None):
        self.db = db
        self.search = search or KnowledgeSearchService()

    # ── Search-index bookkeeping (durable outbox) ────────────────

    async def _enqueue(self, entry_id: UUID, org_id: UUID, operation: str, error: BaseException | None) -> None:
        """Record index work for later, in the caller's transaction (durable)."""
        now = datetime.now(UTC)
        result = await self.db.execute(
            select(KnowledgeIndexOutbox).where(
                KnowledgeIndexOutbox.entry_id == entry_id, KnowledgeIndexOutbox.org_id == org_id
            )
        )
        row = result.scalar_one_or_none()
        if row is None:
            row = KnowledgeIndexOutbox(org_id=org_id, entry_id=entry_id, operation=operation, attempts=0)
            self.db.add(row)
        row.operation = operation
        row.next_attempt_at = now
        row.last_error = repr(error)[:500] if error is not None else None
        await self.db.flush()

    async def _clear_queued(self, entry_id: UUID, org_id: UUID) -> None:
        """The entry's index state is current; drop any queued work for it."""
        await self.db.execute(
            delete(KnowledgeIndexOutbox).where(
                KnowledgeIndexOutbox.org_id == org_id, KnowledgeIndexOutbox.entry_id == entry_id
            )
        )

    async def _sync_index(self, entry: KnowledgeEntry, operation: str) -> str:
        """Index or delete one entry in ES now; queue it durably on failure.

        Returns ``"indexed"`` or ``"pending_index"``.
        """
        try:
            if operation == OP_DELETE:
                await self.search.delete_entry(str(entry.id))
            else:
                await self.search.index_entry(entry.to_dict())
        except _INDEX_ERRORS as exc:
            logger.warning(
                "Search %s for knowledge entry %s deferred to the outbox: %s",
                operation,
                entry.id,
                type(exc).__name__,
            )
            await self._enqueue(entry.id, entry.org_id, operation, exc)
            return "pending_index"
        await self._clear_queued(entry.id, entry.org_id)
        await self._drain_opportunistically(DRAIN_ON_WRITE)
        return "indexed"

    async def _drain_opportunistically(self, limit: int) -> None:
        try:
            await self.reindex_pending(limit=limit)
        except SQLAlchemyError:
            logger.warning("Opportunistic knowledge reindex failed; the task will retry", exc_info=True)

    # ── CRUD ─────────────────────────────────────────────────────

    async def create_entry(self, org_id: UUID, payload: CreateEntryRequest) -> KnowledgeEntry:
        entry = KnowledgeEntry(
            org_id=org_id,
            title=payload.title,
            content=payload.content,
            source_url=payload.source_url,
            source_type=payload.source_type,
            tags=payload.tags,
            credibility_score=payload.credibility_score,
            category=payload.category,
            project_id=payload.project_id,
            metadata_=payload.metadata,
        )
        self.db.add(entry)
        await self.db.flush()
        await self.db.refresh(entry)

        # Attach index status so callers can see if search is lagging
        entry.search_index_status = await self._sync_index(entry, OP_INDEX)  # type: ignore[attr-defined]
        return entry

    async def get_entry(self, org_id: UUID, entry_id: UUID) -> KnowledgeEntry | None:
        result = await self.db.execute(
            select(KnowledgeEntry).where(
                and_(
                    KnowledgeEntry.id == entry_id,
                    KnowledgeEntry.org_id == org_id,
                    KnowledgeEntry.deleted_at.is_(None),
                )
            )
        )
        return result.scalar_one_or_none()

    async def list_entries(
        self,
        org_id: UUID,
        *,
        tags: list[str] | None = None,
        source_type: str | None = None,
        category: str | None = None,
        cursor: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        stmt = (
            select(KnowledgeEntry)
            .where(
                and_(
                    KnowledgeEntry.org_id == org_id,
                    KnowledgeEntry.deleted_at.is_(None),
                )
            )
            .order_by(KnowledgeEntry.created_at.desc())
        )

        if tags:
            stmt = stmt.where(KnowledgeEntry.tags.overlap(tags))
        if source_type:
            stmt = stmt.where(KnowledgeEntry.source_type == source_type)
        if category:
            stmt = stmt.where(KnowledgeEntry.category == category)
        if cursor:
            stmt = stmt.where(KnowledgeEntry.created_at < cursor)

        stmt = stmt.limit(limit + 1)
        result = await self.db.execute(stmt)
        rows = list(result.scalars().all())

        has_more = len(rows) > limit
        items = rows[:limit]

        # Total count
        count_stmt = (
            select(sa_func.count())
            .select_from(KnowledgeEntry)
            .where(
                and_(
                    KnowledgeEntry.org_id == org_id,
                    KnowledgeEntry.deleted_at.is_(None),
                )
            )
        )
        total_result = await self.db.execute(count_stmt)
        total_count = total_result.scalar()

        next_cursor = items[-1].created_at.isoformat() if has_more and items else None

        return {
            "items": items,
            "next_cursor": next_cursor,
            "has_more": has_more,
            "total_count": total_count,
        }

    async def update_entry(self, org_id: UUID, entry_id: UUID, payload: UpdateEntryRequest) -> KnowledgeEntry | None:
        entry = await self.get_entry(org_id, entry_id)
        if not entry:
            return None

        update_data = payload.model_dump(exclude_unset=True)
        if "metadata" in update_data:
            update_data["metadata_"] = update_data.pop("metadata")

        for key, value in update_data.items():
            setattr(entry, key, value)

        await self.db.flush()
        await self.db.refresh(entry)

        entry.search_index_status = await self._sync_index(entry, OP_INDEX)  # type: ignore[attr-defined]
        return entry

    async def delete_entry(self, org_id: UUID, entry_id: UUID) -> bool:
        entry = await self.get_entry(org_id, entry_id)
        if not entry:
            return False

        entry.deleted_at = datetime.now(UTC)
        await self.db.flush()

        # A failed delete used to be logged and forgotten, leaving the entry
        # searchable in ES; it is now queued like any other index change.
        await self._sync_index(entry, OP_DELETE)
        return True

    # ── Reindex pending entries ──────────────────────────────────

    async def reindex_pending(self, limit: int = 100) -> dict[str, Any]:
        """Retry queued search-index work whose retry time has come.

        Reads ``knowledge_index_outbox`` (filtered to the current org by the
        tenant guard; the Celery task runs under a bypass and drains all orgs).
        A success removes the row; a failure bumps ``attempts`` and backs off
        exponentially (30 s doubling, capped at 1 h). The first "ES
        unavailable" error stops the batch: the rest would fail the same way.
        """
        if not self.search.is_configured:
            return {"pending": 0, "succeeded": 0, "failed": 0, "failed_ids": []}

        now = datetime.now(UTC)
        result = await self.db.execute(
            select(KnowledgeIndexOutbox)
            .where(KnowledgeIndexOutbox.next_attempt_at <= now)
            .order_by(KnowledgeIndexOutbox.next_attempt_at)
            .limit(limit)
        )
        rows = list(result.scalars().all())
        if not rows:
            return {"pending": 0, "succeeded": 0, "failed": 0, "failed_ids": []}
        succeeded = 0
        failed_ids: list[str] = []

        for row in rows:
            entry_result = await self.db.execute(
                select(KnowledgeEntry).where(KnowledgeEntry.id == row.entry_id, KnowledgeEntry.org_id == row.org_id)
            )
            entry = entry_result.scalar_one_or_none()
            try:
                if row.operation == OP_DELETE or entry is None or entry.deleted_at is not None:
                    await self.search.delete_entry(str(row.entry_id))
                else:
                    await self.search.index_entry(entry.to_dict())
            except _INDEX_ERRORS as exc:
                row.attempts = (row.attempts or 0) + 1
                row.last_error = repr(exc)[:500]
                row.next_attempt_at = now + _retry_delay(row.attempts)
                failed_ids.append(str(row.entry_id))
                logger.warning(
                    "Reindex retry %d failed for entry %s: %s", row.attempts, row.entry_id, type(exc).__name__
                )
                if not isinstance(exc, ValueError):
                    break
                continue
            await self.db.delete(row)
            succeeded += 1

        await self.db.flush()
        return {
            "pending": len(rows),
            "succeeded": succeeded,
            "failed": len(failed_ids),
            "failed_ids": failed_ids,
        }

    async def get_pending_reindex_ids(self) -> list[str]:
        """Entry IDs (current org) with queued search-index work."""
        result = await self.db.execute(select(KnowledgeIndexOutbox.entry_id))
        return [str(entry_id) for entry_id in result.scalars().all()]

    # ── Search ───────────────────────────────────────────────────

    async def full_text_search(
        self,
        org_id: UUID,
        query: str,
        tags: list[str] | None = None,
        source_type: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search the org's entries. Elasticsearch first; the database when ES
        is not configured, fails, or is behind. The result's ``backend`` names
        which one served it (``elasticsearch`` | ``postgres`` | ``sql_like``).

        "Behind" means the org still has queued index work after the
        opportunistic drain (e.g. a retry backed off): ES would miss those
        entries or return deleted ones, while the database is complete.
        """
        if self.search.is_configured:
            # Entries written while ES was down become findable once it is back.
            await self._drain_opportunistically(DRAIN_ON_SEARCH)
            if await self._has_queued(org_id):
                logger.info("Knowledge index for org %s is behind; serving search from the database", org_id)
            else:
                return await self._es_search_or_fallback(org_id, query, tags, source_type, limit, offset)
        return await database_search(
            self.db,
            org_id,
            query,
            tags=tags,
            source_type=source_type,
            limit=limit,
            offset=offset,
        )

    async def _has_queued(self, org_id: UUID) -> bool:
        result = await self.db.execute(
            select(KnowledgeIndexOutbox.id).where(KnowledgeIndexOutbox.org_id == org_id).limit(1)
        )
        return result.scalar() is not None

    async def _es_search_or_fallback(
        self,
        org_id: UUID,
        query: str,
        tags: list[str] | None,
        source_type: str | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        try:
            result = await self.search.search(
                org_id=str(org_id),
                query=query,
                tags=tags,
                source_type=source_type,
                limit=limit,
                offset=offset,
            )
        except SEARCH_UNAVAILABLE_ERRORS as exc:
            logger.warning(
                "Elasticsearch search failed (%s); serving knowledge search from the database",
                type(exc).__name__,
            )
        else:
            result.setdefault("backend", "elasticsearch")
            return result
        return await database_search(
            self.db,
            org_id,
            query,
            tags=tags,
            source_type=source_type,
            limit=limit,
            offset=offset,
        )

    # ── Import ───────────────────────────────────────────────────

    async def import_entry(
        self,
        org_id: UUID,
        url: str | None = None,
        file_name: str | None = None,
        file_content_base64: str | None = None,
        extract_facts: bool = True,
    ) -> KnowledgeEntry:
        if url:
            extracted = await importer.extract_from_url(url)
        elif file_name and file_content_base64:
            extracted = await importer.extract_from_file(file_name, file_content_base64)
        else:
            raise ValueError("Provide either a URL or file_name + file_content_base64")

        tags: list[str] = []
        credibility: float | None = None

        if extract_facts and extracted.get("content"):
            facts = await importer.extract_key_facts(extracted["content"])
            tags = facts.get("tags", [])
            credibility = facts.get("credibility_score")
            if facts.get("key_facts"):
                extracted["content"] += f"\n\n--- Key Facts ---\n{facts['key_facts']}"

        create_req = CreateEntryRequest(
            title=extracted["title"],
            content=extracted["content"],
            source_url=extracted.get("source_url"),
            source_type=extracted.get("source_type", "manual"),
            tags=tags,
            credibility_score=credibility,
        )
        return await self.create_entry(org_id, create_req)

    # ── AI Summarize ─────────────────────────────────────────────

    async def summarize_entry(self, org_id: UUID, entry_id: UUID) -> dict[str, Any] | None:
        entry = await self.get_entry(org_id, entry_id)
        if not entry:
            return None
        result = await importer.summarize_content(entry.content)
        return {
            "entry_id": str(entry.id),
            "summary": result["summary"],
            "key_points": result["key_points"],
            "suggested_tags": result["suggested_tags"],
        }

    # ── Tags ─────────────────────────────────────────────────────

    async def get_all_tags(self, org_id: UUID) -> dict[str, Any]:
        """Return distinct tags and their counts from the database."""
        stmt = (
            select(
                sa_func.unnest(KnowledgeEntry.tags).label("tag"),
                sa_func.count().label("cnt"),
            )
            .where(
                and_(
                    KnowledgeEntry.org_id == org_id,
                    KnowledgeEntry.deleted_at.is_(None),
                )
            )
            .group_by("tag")
            .order_by(sa_func.count().desc())
        )
        result = await self.db.execute(stmt)
        rows = result.all()
        tags = [r.tag for r in rows]
        counts = {r.tag: r.cnt for r in rows}
        return {"tags": tags, "counts": counts}

    # ── AI Suggestions ───────────────────────────────────────────

    async def get_suggestions(self, org_id: UUID) -> list[dict[str, str]]:
        tag_data = await self.get_all_tags(org_id)
        existing_tags = tag_data.get("tags", [])

        # Get recent titles
        stmt = (
            select(KnowledgeEntry.title)
            .where(
                and_(
                    KnowledgeEntry.org_id == org_id,
                    KnowledgeEntry.deleted_at.is_(None),
                )
            )
            .order_by(KnowledgeEntry.created_at.desc())
            .limit(20)
        )
        result = await self.db.execute(stmt)
        recent_titles = [r[0] for r in result.all()]

        return await importer.suggest_research(existing_tags, recent_titles)


# ── Standalone helper functions ─────────────────────────────────────


def _word_count(text: str | None) -> int:
    """Return the number of whitespace-delimited words in *text*."""
    if not text:
        return 0
    return len(text.split())


async def create_entry_full(
    db: AsyncSession,
    org_id: UUID,
    payload: CreateEntryRequest,
) -> KnowledgeEntry:
    """Create a KnowledgeEntry with category, project_id, and word_count calculation.

    Accepts the standard *CreateEntryRequest* and enriches the stored metadata
    with ``word_count``, and optionally ``category`` / ``project_id`` if
    present in ``payload.metadata``.
    """
    merged_meta: dict[str, Any] = dict(payload.metadata) if payload.metadata else {}
    merged_meta["word_count"] = _word_count(payload.content)

    entry = KnowledgeEntry(
        org_id=org_id,
        title=payload.title,
        content=payload.content,
        source_url=payload.source_url,
        source_type=payload.source_type,
        tags=payload.tags,
        credibility_score=payload.credibility_score,
        metadata_=merged_meta,
    )
    db.add(entry)
    await db.flush()
    await db.refresh(entry)
    return entry


async def update_entry(
    db: AsyncSession,
    entry_id: UUID,
    org_id: UUID,
    payload: UpdateEntryRequest,
) -> KnowledgeEntry | None:
    """Update all mutable fields on an existing KnowledgeEntry.

    Returns ``None`` when the entry does not exist or belongs to a different org.
    """
    result = await db.execute(
        select(KnowledgeEntry).where(
            and_(
                KnowledgeEntry.id == entry_id,
                KnowledgeEntry.org_id == org_id,
                KnowledgeEntry.deleted_at.is_(None),
            )
        )
    )
    entry = result.scalar_one_or_none()
    if not entry:
        return None

    update_data = payload.model_dump(exclude_unset=True)
    if "metadata" in update_data:
        update_data["metadata_"] = update_data.pop("metadata")

    # Recalculate word_count when content changes
    if "content" in update_data:
        meta = dict(entry.metadata_) if entry.metadata_ else {}
        meta["word_count"] = _word_count(update_data["content"])
        update_data["metadata_"] = {**meta, **update_data.get("metadata_", {})}

    for key, value in update_data.items():
        setattr(entry, key, value)

    await db.flush()
    await db.refresh(entry)
    return entry


async def upload_attachment(
    db: AsyncSession,
    entry_id: UUID,
    org_id: UUID,
    file_name: str,
    file_url: str,
    file_size: int | None = None,
    mime_type: str | None = None,
) -> KnowledgeAttachment:
    """Insert a new row into ``knowledge_attachments``."""
    attachment = KnowledgeAttachment(
        org_id=org_id,
        entry_id=entry_id,
        file_name=file_name,
        file_url=file_url,
        file_size=file_size,
        mime_type=mime_type,
    )
    db.add(attachment)
    await db.flush()
    await db.refresh(attachment)
    return attachment


async def list_attachments(
    db: AsyncSession,
    entry_id: UUID,
    org_id: UUID,
) -> list[KnowledgeAttachment]:
    """Return all non-deleted attachments for a given entry and org."""
    result = await db.execute(
        select(KnowledgeAttachment)
        .where(
            and_(
                KnowledgeAttachment.entry_id == entry_id,
                KnowledgeAttachment.org_id == org_id,
                KnowledgeAttachment.deleted_at.is_(None),
            )
        )
        .order_by(KnowledgeAttachment.created_at.desc())
    )
    return list(result.scalars().all())


async def delete_attachment(
    db: AsyncSession,
    entry_id: UUID,
    attachment_id: UUID,
    org_id: UUID,
) -> bool:
    """Soft-delete an attachment. Returns ``True`` if a row was found and marked."""
    result = await db.execute(
        select(KnowledgeAttachment).where(
            and_(
                KnowledgeAttachment.id == attachment_id,
                KnowledgeAttachment.entry_id == entry_id,
                KnowledgeAttachment.org_id == org_id,
                KnowledgeAttachment.deleted_at.is_(None),
            )
        )
    )
    attachment = result.scalar_one_or_none()
    if not attachment:
        return False

    attachment.deleted_at = datetime.now(UTC)
    await db.flush()
    return True


async def import_from_url(
    db: AsyncSession,
    org_id: UUID,
    url: str,
) -> KnowledgeEntry:
    """Fetch *url* (SSRF-safe, via ``importer.extract_from_url``) and create a KnowledgeEntry."""
    extracted = await importer.extract_from_url(url)
    payload = CreateEntryRequest(
        title=extracted["title"][:500] or url[:500],
        content=extracted["content"],
        source_url=url,
        source_type="url",
    )
    return await create_entry_full(db, org_id, payload)
