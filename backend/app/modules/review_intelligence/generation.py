"""LLM-backed review features (P-07): insight summary, back-matter rewrite, email sequence.

All three go through ``llm_orchestration.factory.generate_text``: with no
provider key configured it raises ``LLMProviderNotConfiguredError`` (HTTP
503), and an empty or unparseable model answer raises
``LLMGenerationFailedError`` (also 503). Nothing here returns placeholder
text.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.llm_orchestration.factory import LLMGenerationFailedError, generate_text
from app.modules.llm_orchestration.schemas import TaskTypeEnum
from app.modules.review_intelligence.books import require_book
from app.modules.review_intelligence.models import BookReview
from app.modules.review_intelligence.schemas import (
    BackMatterRequest,
    BackMatterResponse,
    EmailSequenceEmail,
    EmailSequenceRequest,
    EmailSequenceResponse,
    InsightSummaryRequest,
    InsightSummaryResponse,
)

SUMMARY_REVIEW_LIMIT = 50
SUMMARY_BODY_CHARS = 800


def _extract_json(text: str) -> Any:
    """Parse the first JSON object or array in a model answer, or raise 503."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`")
        if stripped.lower().startswith("json"):
            stripped = stripped[4:]
    starts = [i for i in (stripped.find("{"), stripped.find("[")) if i >= 0]
    if not starts:
        raise LLMGenerationFailedError("the model answer contained no JSON")
    try:
        value, _ = json.JSONDecoder().raw_decode(stripped[min(starts) :])
    except json.JSONDecodeError as exc:
        raise LLMGenerationFailedError("the model answer was not valid JSON") from exc
    return value


async def summarize_reviews(db: AsyncSession, org_id: uuid.UUID, data: InsightSummaryRequest) -> InsightSummaryResponse:
    stmt = (
        select(BookReview.star_rating, BookReview.title, BookReview.body)
        .where(
            BookReview.org_id == org_id,
            BookReview.deleted_at.is_(None),
            BookReview.is_competitor.is_(False),
        )
        .order_by(BookReview.review_date.desc())
        .limit(SUMMARY_REVIEW_LIMIT)
    )
    if data.book_id is not None:
        await require_book(db, org_id, data.book_id)
        stmt = stmt.where(BookReview.book_id == data.book_id)
    rows = (await db.execute(stmt)).all()
    usable = [r for r in rows if (r.body or r.title)]
    if not usable:
        raise HTTPException(status_code=422, detail="No reviews with text to summarise")

    lines = []
    for i, r in enumerate(usable, start=1):
        text = " ".join(filter(None, [r.title, (r.body or "")[:SUMMARY_BODY_CHARS]]))
        lines.append(f"{i}. [{float(r.star_rating):.1f}/5] {text}")
    prompt = (
        "Summarise what readers say in these book reviews for the author. Cover what readers "
        "praise, what they criticise, and one or two concrete suggestions. 120-200 words, plain "
        "prose, no headings. Quote nothing that is not in the reviews.\n\nReviews:\n" + "\n".join(lines)
    )
    summary = await generate_text(
        prompt,
        task_type=TaskTypeEnum.REVIEW_SENTIMENT,
        max_tokens=600,
        org_id=str(org_id),
    )
    return InsightSummaryResponse(summary=summary.strip(), review_count=len(usable), computed_at=datetime.now(UTC))


async def optimize_back_matter(db: AsyncSession, org_id: uuid.UUID, data: BackMatterRequest) -> BackMatterResponse:
    book_line = ""
    if data.book_id is not None:
        book_line = f"Book title: {await require_book(db, org_id, data.book_id)}\n"
    prompt = (
        "You review the 'please leave a review' request authors put at the end of their book. "
        "Score the current text from 0 to 100 for how likely it is to get readers to leave a "
        "review (clear ask, gratitude, brevity, a direct link placeholder, no pressure or "
        "incentives that break store rules). Then rewrite it.\n"
        f"{book_line}Current text:\n{data.current_text}\n\n"
        'Answer with ONLY a JSON object: {"score": <0-100 integer>, "improved_text": "<rewrite>", '
        '"tips": ["<short tip>", ...]} with 2-5 tips.'
    )
    answer = await generate_text(prompt, task_type=TaskTypeEnum.BLURB_AD_COPY, max_tokens=900, org_id=str(org_id))
    parsed = _extract_json(answer)
    try:
        if not isinstance(parsed, dict):
            raise ValueError("expected an object")
        improved = str(parsed["improved_text"]).strip()
        if not improved:
            raise ValueError("empty improved_text")
        return BackMatterResponse(
            score=max(0, min(100, int(parsed["score"]))),
            improved_text=improved,
            tips=[str(t).strip() for t in (parsed.get("tips") or []) if str(t).strip()][:5],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise LLMGenerationFailedError(f"the model answer had the wrong shape: {exc}") from exc


async def generate_email_sequence(
    db: AsyncSession, org_id: uuid.UUID, data: EmailSequenceRequest
) -> EmailSequenceResponse:
    title = await require_book(db, org_id, data.book_id)
    days = sorted({d for d in data.timing if 0 <= d <= 365})
    if not days:
        raise HTTPException(status_code=422, detail="timing needs days between 0 and 365")
    prompt = (
        f"Write a {len(days)}-email follow-up sequence asking readers of the book \"{title}\" to leave "
        f"an honest review. The emails go out {', '.join(str(d) for d in days)} days after purchase. "
        "Friendly, short, one clear ask per email, a [REVIEW_LINK] placeholder, no incentives for "
        "reviews (store rules forbid them).\n"
        'Answer with ONLY a JSON array: [{"send_day": <int>, "subject": "<subject>", "body": "<body>"}, ...] '
        "with one entry per send day, in order."
    )
    answer = await generate_text(prompt, task_type=TaskTypeEnum.BLURB_AD_COPY, max_tokens=1800, org_id=str(org_id))
    parsed = _extract_json(answer)
    try:
        if not isinstance(parsed, list) or not parsed:
            raise ValueError("expected a non-empty array")
        emails = []
        for item, day in zip(parsed, days, strict=False):
            subject = str(item["subject"]).strip()
            body = str(item["body"]).strip()
            if not subject or not body:
                raise ValueError("empty subject or body")
            emails.append(EmailSequenceEmail(subject=subject, body=body, send_day=int(item.get("send_day", day))))
    except (KeyError, TypeError, ValueError) as exc:
        raise LLMGenerationFailedError(f"the model answer had the wrong shape: {exc}") from exc
    return EmailSequenceResponse(emails=emails)
