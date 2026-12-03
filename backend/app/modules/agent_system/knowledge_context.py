"""Knowledge-vault retrieval for agent prompts (P-02, T-012).

Before an agent calls the LLM, the executor asks the org's knowledge vault
(its existing Elasticsearch search, ``KnowledgeService.full_text_search``) for
entries relevant to the task and puts the best ones into the prompt, inside a
token budget. Retrieval is best-effort: when the vault search fails (ES down,
timeout, anything), the task runs without context and the failure is logged.

Only the vault's public search API is called; nothing in knowledge_vault is
changed.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# Upper bound on what retrieved context may add to a prompt, in tokens
# (estimated at ~4 characters per token for English text).
KNOWLEDGE_CONTEXT_TOKEN_BUDGET = 1500
CHARS_PER_TOKEN = 4
# How many vault hits to ask for, and how long the search may take.
KNOWLEDGE_SEARCH_LIMIT = 5
KNOWLEDGE_SEARCH_TIMEOUT_SECONDS = 5.0
# Longest query sent to the vault (the task's title + instructions).
MAX_QUERY_CHARS = 500


async def search_vault(db: AsyncSession, org_id: uuid.UUID, query: str, limit: int) -> list[dict[str, Any]]:
    """Run the knowledge vault's full-text search for one org. Raises on failure."""
    from app.modules.knowledge_vault.search import KnowledgeSearchService
    from app.modules.knowledge_vault.service import KnowledgeService

    search = KnowledgeSearchService()
    try:
        result = await KnowledgeService(db, search=search).full_text_search(org_id, query, limit=limit)
    finally:
        try:
            await search.close()
        except Exception:  # closing a client that never connected must not mask the result
            logger.debug("Closing the knowledge search client failed", exc_info=True)
    hits = result.get("hits", []) if isinstance(result, dict) else []
    return [h for h in hits if isinstance(h, dict)]


def _estimate_tokens(text: str) -> int:
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def format_context(hits: list[dict[str, Any]], token_budget: int = KNOWLEDGE_CONTEXT_TOKEN_BUDGET) -> str:
    """Render vault hits as a prompt section that fits within ``token_budget``.

    Hits are taken in the order the vault ranked them. A hit that does not fit
    is truncated to the remaining budget; once the budget is spent the rest
    are dropped.
    """
    header = "Relevant notes from the organization's knowledge vault:"
    remaining = token_budget - _estimate_tokens(header)
    blocks: list[str] = []
    for hit in hits:
        if remaining <= 0:
            break
        title = str(hit.get("title") or "Untitled").strip()
        snippet = str(hit.get("content_snippet") or hit.get("content") or "").strip()
        if not snippet:
            continue
        block = f"- {title}: {snippet}"
        cost = _estimate_tokens(block)
        if cost > remaining:
            block = block[: max(0, remaining * CHARS_PER_TOKEN - 1)].rstrip() + "…"
            cost = remaining
        blocks.append(block)
        remaining -= cost
    if not blocks:
        return ""
    return "\n".join([header, *blocks])


async def build_knowledge_context(
    db: AsyncSession,
    org_id: uuid.UUID,
    query: str,
    *,
    token_budget: int = KNOWLEDGE_CONTEXT_TOKEN_BUDGET,
) -> tuple[str, int]:
    """Return (context text, number of hits used); ("", 0) when there is none.

    Never raises: a vault failure is logged and the task proceeds without it.
    """
    query = " ".join(query.split())[:MAX_QUERY_CHARS]
    if not query:
        return "", 0
    try:
        hits = await asyncio.wait_for(
            search_vault(db, org_id, query, KNOWLEDGE_SEARCH_LIMIT),
            timeout=KNOWLEDGE_SEARCH_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.warning(
            "Knowledge vault search failed for org %s; running the agent task without vault context (%s: %s)",
            org_id,
            type(exc).__name__,
            exc,
        )
        return "", 0
    text = format_context(hits, token_budget)
    return text, text.count("\n- ")
