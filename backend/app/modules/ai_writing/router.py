"""API router for the AI Writing Studio module (mounted at /api/v1).

Every route is backed by the database through ``service`` and scoped to the
caller's organization: a book, chapter, version or session belonging to
another org is a 404, indistinguishable from one that does not exist. Reads
are open to every member role; writes need WRITE_ROLES.

In the Writing Studio the *book* id is the identity: the book list, the
editor route /writing/{id}, every /books/{id}/manuscript/... call, and the
/manuscripts/{id}/... routes all take it (a Manuscript id is accepted by
/manuscripts/{id} too).

Books
  GET    /books                                  -- List the org's books
  POST   /books                                  -- Create a book (+ project, manuscript)
  GET    /books/{id}                             -- Get a book
  PATCH  /books/{id}                             -- Update a book
  DELETE /books/{id}                             -- Soft-delete a book
  GET    /manuscripts                            -- Same list as GET /books
  POST   /manuscripts                            -- Same as POST /books
  GET    /manuscripts/{id}                       -- Book with its chapters
  PATCH  /manuscripts/{id}                       -- Same as PATCH /books/{id}
  DELETE /manuscripts/{id}                       -- Same as DELETE /books/{id}
  POST   /manuscripts/{id}/export                -- Export (file returned as a data: URL)

Manuscript / chapters
  GET    /books/{id}/manuscript                  -- Full manuscript
  GET    /books/{id}/manuscript/chapters         -- List chapters
  POST   /books/{id}/manuscript/chapters         -- Create chapter
  PATCH  /books/{id}/manuscript/chapters/reorder -- Reorder chapters
  GET    /books/{id}/manuscript/chapters/{cid}   -- Get chapter
  PUT    /books/{id}/manuscript/chapters/{cid}   -- Update chapter (snapshots a version)
  DELETE /books/{id}/manuscript/chapters/{cid}   -- Soft-delete chapter
  GET    /manuscripts/{id}/chapters/{cid}/versions                 -- Chapter versions
  POST   /manuscripts/{id}/chapters/{cid}/versions/{vid}/restore   -- Restore a version

Analysis
  POST   /books/{id}/manuscript/analyze          -- Readability, pacing, word count
  GET    /books/{id}/manuscript/readability-score
  GET    /writing/readability/{chapter_id}       -- One chapter's readability
  POST   /writing/readability                    -- Readability of raw text

Sessions / analytics
  GET    /writing-sessions                       -- Recent sessions
  POST   /writing-sessions                       -- Record a finished session
  POST   /writing/sessions/start                 -- Open a session
  PATCH  /writing/sessions/{id}/end              -- Close a session
  GET    /writing/analytics                      -- Aggregates over a period

AI (503 with a message when no LLM provider is configured)
  POST   /generate                               -- Unified generation (SSE or JSON)
  POST   /writing/generate                       -- Writing Studio action generation
  POST   /books/{id}/outline/generate            -- Outline for a book
  POST   /writing/outline/generate               -- Standalone outline
  POST   /writing/generate-outline               -- Outline in the generator's shape
  POST   /writing/create-from-outline            -- Book + chapters from an outline (no LLM)
"""

from __future__ import annotations

from itertools import pairwise
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, require_role
from app.core.exceptions import AppException
from app.database import get_db
from app.modules.ai_writing import generator, schemas, service
from app.modules.ai_writing.generator import generate_stream, generate_sync

router = APIRouter()

# Reads stay open to every member role; anything that writes (or spends LLM
# credit) needs one of these. Module-local by decision D-3.
WRITE_ROLES = ("owner", "admin", "editor", "writer")

_writer = require_role(*WRITE_ROLES)


# ---------------------------------------------------------------------------
# Books
# ---------------------------------------------------------------------------


@router.get("/books", response_model=list[schemas.BookEntry], summary="List books")
async def list_books(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """All live books in the caller's organization, most recently updated first."""
    return await service.list_books(db, current_user["org_id"])


@router.post(
    "/books",
    response_model=schemas.BookEntry,
    status_code=status.HTTP_201_CREATED,
    summary="Create book",
)
async def create_book(
    data: schemas.BookCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    """Create a book with its manuscript. Without ``project_id`` a project of
    type "book" is created for it."""
    return await service.create_book(db, current_user["org_id"], data)


@router.get("/books/{book_id}", response_model=schemas.BookEntry, summary="Get book")
async def get_book(
    book_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await service.get_book_entry(db, current_user["org_id"], book_id)


@router.patch("/books/{book_id}", response_model=schemas.BookEntry, summary="Update book")
async def update_book(
    book_id: UUID,
    data: schemas.BookUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    return await service.update_book(db, current_user["org_id"], book_id, data)


@router.delete("/books/{book_id}", summary="Delete book")
async def delete_book(
    book_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    return await service.delete_book(db, current_user["org_id"], book_id)


# /manuscripts: the names the New Manuscript modal and the manuscript card
# menu use for the same resource.


@router.get("/manuscripts", response_model=list[schemas.BookEntry], summary="List manuscripts")
async def list_manuscripts(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await service.list_books(db, current_user["org_id"])


@router.post(
    "/manuscripts",
    response_model=schemas.BookEntry,
    status_code=status.HTTP_201_CREATED,
    summary="Create manuscript",
)
async def create_manuscript(
    data: schemas.BookCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    return await service.create_book(db, current_user["org_id"], data)


@router.get("/manuscripts/{manuscript_id}", response_model=schemas.ManuscriptResponse, summary="Get manuscript")
async def get_manuscript_by_ref(
    manuscript_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    book = await service.resolve_book_ref(db, current_user["org_id"], manuscript_id)
    return await service.get_manuscript(db, book.id)


@router.patch("/manuscripts/{manuscript_id}", response_model=schemas.BookEntry, summary="Update manuscript")
async def update_manuscript(
    manuscript_id: UUID,
    data: schemas.BookUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    book = await service.resolve_book_ref(db, current_user["org_id"], manuscript_id)
    return await service.update_book(db, current_user["org_id"], book.id, data)


@router.delete("/manuscripts/{manuscript_id}", summary="Delete manuscript")
async def delete_manuscript(
    manuscript_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    book = await service.resolve_book_ref(db, current_user["org_id"], manuscript_id)
    return await service.delete_book(db, current_user["org_id"], book.id)


@router.post(
    "/manuscripts/{manuscript_id}/export",
    response_model=schemas.ManuscriptExportResponse,
    summary="Export manuscript",
)
async def export_manuscript(
    manuscript_id: UUID,
    data: schemas.ExportRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Render the manuscript (docx, pdf, epub, txt, markdown) and return it
    inline as a ``data:`` URL the client downloads directly."""
    book = await service.resolve_book_ref(db, current_user["org_id"], manuscript_id)
    return await service.export_book(db, book.id, data.format)


# ---------------------------------------------------------------------------
# Manuscript + chapters
# ---------------------------------------------------------------------------


@router.get("/books/{book_id}/manuscript", response_model=schemas.ManuscriptResponse, summary="Get full manuscript")
async def get_manuscript(
    book_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """The book's manuscript with all chapters in order."""
    await service.require_book(db, current_user["org_id"], book_id)
    return await service.get_manuscript(db, book_id)


@router.get(
    "/books/{book_id}/manuscript/chapters",
    response_model=list[schemas.ChapterContent],
    summary="List chapters",
)
async def list_chapters(
    book_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await service.require_book(db, current_user["org_id"], book_id)
    return await service.list_chapters(db, book_id)


@router.post(
    "/books/{book_id}/manuscript/chapters",
    response_model=schemas.ChapterContent,
    status_code=status.HTTP_201_CREATED,
    summary="Create chapter",
)
async def create_chapter(
    book_id: UUID,
    data: schemas.ChapterCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    await service.require_book(db, current_user["org_id"], book_id)
    return await service.create_chapter(db, book_id, data, org_id=current_user["org_id"])


@router.patch(
    "/books/{book_id}/manuscript/chapters/reorder",
    response_model=list[schemas.ChapterContent],
    summary="Reorder chapters",
)
async def reorder_chapters(
    book_id: UUID,
    data: schemas.ChapterReorderRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    await service.require_book(db, current_user["org_id"], book_id)
    return await service.reorder_chapters(db, book_id, data)


@router.get(
    "/books/{book_id}/manuscript/chapters/{chapter_id}",
    response_model=schemas.ChapterContent,
    summary="Get chapter",
)
async def get_chapter(
    book_id: UUID,
    chapter_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await service.require_book(db, current_user["org_id"], book_id)
    return await service.get_chapter(db, book_id, chapter_id)


@router.put(
    "/books/{book_id}/manuscript/chapters/{chapter_id}",
    response_model=schemas.ChapterContent,
    summary="Update chapter",
)
async def update_chapter(
    book_id: UUID,
    chapter_id: UUID,
    data: schemas.ChapterUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    """Update title, content or order. Overwritten content is kept as a
    version snapshot (first save, then every 5 minutes or 100 words)."""
    await service.require_book(db, current_user["org_id"], book_id)
    return await service.update_chapter(
        db, book_id, chapter_id, data, user_id=current_user["user_id"], org_id=current_user["org_id"]
    )


@router.delete("/books/{book_id}/manuscript/chapters/{chapter_id}", summary="Delete chapter")
async def delete_chapter(
    book_id: UUID,
    chapter_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    await service.require_book(db, current_user["org_id"], book_id)
    return await service.delete_chapter(db, book_id, chapter_id)


@router.get(
    "/manuscripts/{manuscript_id}/chapters/{chapter_id}/versions",
    response_model=list[schemas.ChapterVersionEntry],
    summary="List chapter versions",
)
async def list_chapter_versions(
    manuscript_id: UUID,
    chapter_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    book = await service.resolve_book_ref(db, current_user["org_id"], manuscript_id)
    return await service.list_chapter_versions(db, book.id, chapter_id)


@router.post(
    "/manuscripts/{manuscript_id}/chapters/{chapter_id}/versions/{version_id}/restore",
    response_model=schemas.ChapterContent,
    summary="Restore chapter version",
)
async def restore_chapter_version(
    manuscript_id: UUID,
    chapter_id: UUID,
    version_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    book = await service.resolve_book_ref(db, current_user["org_id"], manuscript_id)
    return await service.restore_chapter_version(db, book.id, chapter_id, version_id)


# ---------------------------------------------------------------------------
# Analysis / readability
# ---------------------------------------------------------------------------


@router.post(
    "/books/{book_id}/manuscript/analyze",
    response_model=schemas.ManuscriptAnalysis,
    summary="Analyze manuscript",
)
async def analyze_manuscript(
    book_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await service.require_book(db, current_user["org_id"], book_id)
    return await service.analyze_manuscript(db, book_id)


@router.get(
    "/books/{book_id}/manuscript/readability-score",
    response_model=schemas.ReadabilityScore,
    summary="Get readability score",
)
async def get_readability_score(
    book_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await service.require_book(db, current_user["org_id"], book_id)
    return await service.get_readability_score(db, book_id)


@router.get("/writing/readability/{chapter_id}", summary="Get chapter readability scores")
async def get_chapter_readability(
    chapter_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await service.get_chapter_readability(db, current_user["org_id"], chapter_id)


_PASSIVE_AUXILIARIES = frozenset({"was", "were", "been", "being", "is", "are", "am"})


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def count_simple_passives(text: str) -> int:
    r"""Count ``be-verb + word ending in -ed`` pairs, without a regex.

    Same count as ``re.findall(r"\b(was|were|been|being|is|are|am)\b\s+\w+ed\b",
    text, re.IGNORECASE)``: the auxiliary is the trailing word-run of one
    whitespace-separated token, and the leading word-run of the next token
    ends in "ed". One pass over the tokens, so the cost is linear in the text
    (the regex was reachable from HTTP with unbounded input).
    """
    tokens = text.split()
    count = 0
    for current, nxt in pairwise(tokens):
        start = len(current)
        while start > 0 and _is_word_char(current[start - 1]):
            start -= 1
        if current[start:].lower() not in _PASSIVE_AUXILIARIES:
            continue
        run = 0
        while run < len(nxt) and _is_word_char(nxt[run]):
            run += 1
        if run >= 3 and nxt[run - 2 : run].lower() == "ed":
            count += 1
    return count


@router.post(
    "/writing/readability",
    summary="Compute readability metrics",
    description="Compute readability metrics for arbitrary text using textstat.",
)
async def compute_readability(
    body: dict,
    current_user: dict = Depends(get_current_user),
):
    """Compute readability metrics for arbitrary text."""
    import textstat

    text = body.get("text", "")
    if not text.strip():
        return {
            "grade_level": 0,
            "flesch_ease": 0,
            "flesch_label": "N/A",
            "passive_voice_pct": 0,
            "avg_sentence_length": 0,
            "word_count": 0,
            "suggestions": [],
        }

    words = text.split()
    word_count = len(words)
    sentences = [s.strip() for s in text.replace("!", ".").replace("?", ".").split(".") if s.strip()]
    sentence_count = max(len(sentences), 1)
    avg_sentence_length = round(word_count / sentence_count, 1)

    grade = round(textstat.flesch_kincaid_grade(text), 1)
    flesch = round(textstat.flesch_reading_ease(text), 1)

    # Flesch label
    if flesch >= 90:
        flesch_label = "Very Easy"
    elif flesch >= 80:
        flesch_label = "Easy"
    elif flesch >= 70:
        flesch_label = "Fairly Easy"
    elif flesch >= 60:
        flesch_label = "Standard"
    elif flesch >= 50:
        flesch_label = "Fairly Difficult"
    elif flesch >= 30:
        flesch_label = "Difficult"
    else:
        flesch_label = "Very Confusing"

    # Passive voice detection (simple heuristic)
    passive_pct = round(count_simple_passives(text) / max(sentence_count, 1) * 100, 1)

    # Suggestions
    suggestions: list[str] = []
    if grade > 12:
        suggestions.append("Consider simplifying sentences for a broader audience.")
    if avg_sentence_length > 25:
        suggestions.append("Try breaking up longer sentences.")
    if passive_pct > 15:
        suggestions.append("Reduce passive voice for more engaging writing.")
    if flesch < 50:
        suggestions.append("The text may be difficult to read. Consider using simpler words.")

    return {
        "grade_level": grade,
        "flesch_ease": flesch,
        "flesch_label": flesch_label,
        "passive_voice_pct": passive_pct,
        "avg_sentence_length": avg_sentence_length,
        "word_count": word_count,
        "suggestions": suggestions,
    }


# ---------------------------------------------------------------------------
# Writing sessions + analytics
# ---------------------------------------------------------------------------


@router.get(
    "/writing-sessions",
    response_model=list[schemas.WritingSessionEntry],
    summary="List writing sessions",
)
async def list_writing_sessions(
    book_id: UUID | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """The organization's recent writing sessions, newest first."""
    if book_id is not None:
        await service.require_book(db, current_user["org_id"], book_id)
    return await service.list_org_sessions(db, current_user["org_id"], book_id, limit)


@router.post(
    "/writing-sessions",
    response_model=schemas.WritingSessionRecord,
    status_code=status.HTTP_201_CREATED,
    summary="Record writing session",
)
async def record_writing_session(
    data: schemas.WritingSessionCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    """Record a finished writing session against one of the org's books."""
    await service.require_book(db, current_user["org_id"], data.book_id)
    return await service.record_writing_session(db, current_user["user_id"], data, org_id=current_user["org_id"])


@router.post(
    "/writing/sessions/start",
    status_code=status.HTTP_201_CREATED,
    summary="Start writing session",
)
async def start_writing_session(
    data: schemas.WritingSessionStartRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    """Open a session. ``manuscript_id`` is the book id (or a manuscript id)."""
    if data.manuscript_id is None:
        raise AppException(status_code=422, code="VALIDATION_ERROR", message="manuscript_id is required")
    return await service.start_org_session(
        db,
        current_user["org_id"],
        current_user["user_id"],
        data.manuscript_id,
        data.chapter_id,
    )


@router.patch(
    "/writing/sessions/{session_id}/end",
    response_model=schemas.WritingSessionEndResponse,
    summary="End writing session",
)
async def end_writing_session(
    session_id: UUID,
    data: schemas.WritingSessionEndRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    """Close the caller's own session with its final word count and duration."""
    return await service.end_org_session(
        db,
        current_user["org_id"],
        current_user["user_id"],
        session_id,
        data.words_written,
        data.duration_seconds,
    )


@router.get(
    "/writing/analytics",
    response_model=schemas.WritingAnalyticsResponse,
    summary="Get writing analytics",
)
async def get_writing_analytics(
    period: str = Query("30d", description="7d, 30d, 90d, 365d or all"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Totals, daily words, per-book split, streak and session log."""
    return await service.writing_analytics(db, current_user["org_id"], period)


# ---------------------------------------------------------------------------
# AI generation -- 503 with a message when no LLM provider is configured
# ---------------------------------------------------------------------------


@router.post(
    "/generate",
    response_model=schemas.GenerateResponse | None,
    summary="AI content generation",
    description="Unified AI content generation endpoint. Supports SSE streaming and synchronous modes.",
)
async def generate(
    request: schemas.GenerateRequest,
    current_user: dict = Depends(_writer),
):
    """When ``stream=true`` (default) returns SSE events (token, quality,
    complete, error); otherwise a GenerateResponse."""
    if request.stream:
        # Checked before the response starts: once the 200 and the
        # event-stream headers are sent, the status can no longer say 503.
        generator.ensure_llm_available()
        return StreamingResponse(
            generate_stream(request),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
    return await generate_sync(request)


_ACTION_ALIASES = {"brainstorm": "ideas"}


@router.post("/writing/generate", response_model=schemas.AIWriteResponse, summary="AI writing generation")
async def generate_writing(
    data: schemas.AIWriteRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    """Run one Writing Studio action (write, rewrite, expand, shorten,
    continue, brainstorm) with the chapter's text as context."""
    generator.ensure_llm_available()
    book = await service.resolve_book_ref(db, current_user["org_id"], data.manuscript_id)
    previous = ""
    if data.chapter_id is not None:
        chapter = await service.get_chapter(db, book.id, data.chapter_id)
        previous = chapter.content[-4000:]
    request = schemas.ActionGenerateRequest(
        action=schemas.WritingAction(_ACTION_ALIASES.get(data.action, data.action)),
        project_id=book.project_id,
        instruction=data.instruction,
        selected_text=data.selected_text,
        previous_content=previous,
        tone=data.tone,
        length=data.length,
        stream=False,
    )
    result = await generator.action_generate_sync(request)
    return schemas.AIWriteResponse(content=result.content, word_count=result.word_count, model_used=result.model_used)


@router.post(
    "/books/{book_id}/outline/generate",
    response_model=schemas.OutlineResponse,
    summary="Generate book outline",
)
async def generate_outline(
    book_id: UUID,
    data: schemas.OutlineRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    await service.require_book(db, current_user["org_id"], book_id)
    generator.ensure_llm_available()
    return await service.generate_outline(db, book_id, data)


@router.post(
    "/writing/outline/generate",
    response_model=schemas.OutlineGenerateResponse,
    summary="Generate standalone book outline",
)
async def generate_outline_standalone(
    data: schemas.OutlineGenerateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    """AI-generate an outline from title, genre and options; needs no book."""
    generator.ensure_llm_available()
    return await service.generate_outline_standalone(data, db)


@router.post(
    "/writing/generate-outline",
    response_model=schemas.EnhancedOutlineResponse,
    summary="Generate enhanced outline",
)
async def generate_outline_enhanced(
    data: schemas.EnhancedOutlineRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    """The standalone outline, in the shape the outline generator UI edits."""
    generator.ensure_llm_available()
    num_chapters = min(max(data.chapter_count, 3), 50)
    premise_parts = [p for p in (data.unique_angle, f"Book type: {data.type}" if data.type else None) if p]
    outline = await service.generate_outline_standalone(
        schemas.OutlineGenerateRequest(
            book_title=data.title,
            genre=data.genre or "general",
            target_audience=data.target_audience or None,
            num_chapters=num_chapters,
            premise=". ".join(premise_parts) or None,
        ),
        db,
    )
    default_words = data.word_count_target // max(len(outline.chapters), 1) if data.word_count_target else 0
    return schemas.EnhancedOutlineResponse(
        chapters=[
            schemas.EnhancedOutlineChapter(
                title=ch.title,
                summary=ch.description,
                target_words=ch.estimated_word_count or default_words,
                key_points=ch.key_points,
            )
            for ch in outline.chapters
        ]
    )


@router.post(
    "/writing/create-from-outline",
    response_model=schemas.ManuscriptResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create manuscript from outline",
)
async def create_from_outline(
    data: schemas.CreateFromOutlineRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    """Create a book with one empty chapter per outline entry (no LLM call)."""
    return await service.create_book_from_outline(db, current_user["org_id"], data)
