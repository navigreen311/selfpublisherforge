"""AI content generation engine.

Handles prompt construction, SSE streaming, and quality post-checks
for the unified /generate endpoint AND the 6-action Writing Studio
generation endpoint.

Supported actions (ActionGenerateRequest):
  - write:    Generate new content from instruction + context
  - rewrite:  Improve selected text (clarity, quality)
  - expand:   Add detail and elaboration to selection
  - shorten:  Condense selection preserving key information
  - continue: Continue writing from cursor position
  - ideas:    Brainstorm 5 bullet-point directions

SSE streaming format:
  data: {"type": "token", "content": "word "}
  data: {"type": "complete", "content": "full text", "word_count": 123}
"""

from __future__ import annotations

import importlib.util
import json
import logging
import re
import sys
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

from app.config import get_settings
from app.core.exceptions import AppException
from app.modules.ai_writing.prompts import get_action_prompt, get_prompt
from app.modules.ai_writing.readability import analyze_readability
from app.modules.ai_writing.schemas import (
    ActionGenerateRequest,
    ActionGenerateResponse,
    GenerateRequest,
    GenerateResponse,
)

logger = logging.getLogger(__name__)
settings = get_settings()


# ---------------------------------------------------------------------------
# LLM provider resolution (lazy: decided on use, never at import time)
# ---------------------------------------------------------------------------
#
# This used to raise RuntimeError at *import* time when neither the anthropic
# nor the openai SDK was installed. Every route in the module imports this
# file, so a missing SDK took down manuscript and chapter CRUD -- which needs no
# LLM at all -- along with the generation endpoints. It also only checked that
# an SDK was importable, not that a key was configured, so with the default
# placeholder keys a generation call reached the provider and failed there.
#
# The provider is now resolved when a generation is requested, and "no
# provider" is a 503 the caller can show, not an import error.

_PLACEHOLDER_KEYS = frozenset({"", "YOUR_ANTHROPIC_API_KEY_HERE", "YOUR_OPENAI_API_KEY_HERE"})


class LLMUnavailableError(AppException):
    """No usable LLM provider is configured (503)."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            status_code=503,
            code="LLM_NOT_CONFIGURED",
            message=message
            or (
                "AI generation is unavailable: no LLM provider is configured. "
                "Set ANTHROPIC_API_KEY or OPENAI_API_KEY and install the matching SDK."
            ),
        )


class LLMProviderError(AppException):
    """The configured provider failed to answer (502)."""

    def __init__(self, detail: str) -> None:
        super().__init__(
            status_code=502,
            code="LLM_PROVIDER_ERROR",
            message=f"The AI provider failed to generate a response: {detail}",
        )


def client_error_text(exc: BaseException) -> str:
    """What a client may be told about a failed generation (CodeQL #12).

    An ``AppException``'s message is written for the client. Anything else
    (a provider SDK's ConnectionError/ValueError, a timeout) can carry
    internal detail -- URLs, request ids, payload fragments -- so only its
    kind is reported; the exception itself is logged where it is caught.
    """
    if isinstance(exc, AppException):
        return str(exc.message)
    return str(LLMProviderError(_failure_reason(exc)).message)


def _failure_reason(exc: BaseException) -> str:
    """The kind of a provider failure, without its (internal) text."""
    if isinstance(exc, TimeoutError):
        return "the request timed out"
    if isinstance(exc, ConnectionError):
        return "the provider could not be reached"
    return "the provider could not complete the request"


def _sdk_installed(module: str) -> bool:
    if module in sys.modules:
        return sys.modules[module] is not None
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _key_configured(value: str | None) -> bool:
    # The factory's rule, so "configured" means the same thing here as where
    # the providers are built.
    from app.modules.llm_orchestration.factory import is_configured_api_key

    return value not in _PLACEHOLDER_KEYS and is_configured_api_key(value)


def get_llm_provider() -> str | None:
    """Return "anthropic" or "openai" for the first usable provider, else None.

    Usable means the SDK is importable AND a real (non-placeholder) key is set.
    """
    if _sdk_installed("anthropic") and _key_configured(settings.ANTHROPIC_API_KEY):
        return "anthropic"
    if _sdk_installed("openai") and _key_configured(settings.OPENAI_API_KEY):
        return "openai"
    return None


def ensure_llm_available() -> str:
    """Return the provider name, or raise LLMUnavailableError (503)."""
    provider = get_llm_provider()
    if provider is None:
        raise LLMUnavailableError()
    return provider


# ---------------------------------------------------------------------------
# Grammar checking (rule-based)
# ---------------------------------------------------------------------------

# Common confused-word patterns: (regex, description, suggestion)
_CONFUSED_WORDS: list[tuple[re.Pattern[str], str, str]] = [
    (
        re.compile(r"\btheir\s+(is|was|are|were|has|have|will|shall|can|could|would|should)\b", re.IGNORECASE),
        "Possible confused word: 'their' (possessive) may should be 'there' (location/existence)",
        "there",
    ),
    (
        re.compile(
            r"\bthere\s+(car|house|book|dog|cat|name|idea|plan|work|team|friend|mother|father)\b", re.IGNORECASE
        ),
        "Possible confused word: 'there' may should be 'their' (possessive)",
        "their",
    ),
    (
        re.compile(r"\byour\s+(welcome|right|wrong|going|coming|doing|making|getting)\b", re.IGNORECASE),
        "Possible confused word: 'your' (possessive) may should be 'you're' (you are)",
        "you're",
    ),
    (
        re.compile(r"\bits\s+a\s+(good|bad|great|nice|long|short|big|small)\b", re.IGNORECASE),
        "Check usage: 'its' (possessive) vs. \"it's\" (it is)",
        "it's",
    ),
    (
        re.compile(r"\bthen\s+(I|you|he|she|we|they)\b"),
        "Possible confused word: 'then' (time) may should be 'than' (comparison)",
        "than",
    ),
    (
        re.compile(r"\baffect\b(?=\s+(?:is|was|the))", re.IGNORECASE),
        "Possible confused word: 'affect' (verb) may should be 'effect' (noun)",
        "effect",
    ),
    (
        re.compile(r"\beffect\b(?=\s+(?:a change|the outcome|him|her|them|us|me|you))", re.IGNORECASE),
        "Possible confused word: 'effect' (noun) may should be 'affect' (verb)",
        "affect",
    ),
    (
        re.compile(r"\balot\b", re.IGNORECASE),
        "'alot' is not a word",
        "a lot",
    ),
    (
        re.compile(r"\bcould of\b", re.IGNORECASE),
        "'could of' should be 'could have'",
        "could have",
    ),
    (
        re.compile(r"\bshould of\b", re.IGNORECASE),
        "'should of' should be 'should have'",
        "should have",
    ),
    (
        re.compile(r"\bwould of\b", re.IGNORECASE),
        "'would of' should be 'would have'",
        "would have",
    ),
    (
        re.compile(r"\bmight of\b", re.IGNORECASE),
        "'might of' should be 'might have'",
        "might have",
    ),
    (
        re.compile(r"\bdefinately\b", re.IGNORECASE),
        "Misspelling of 'definitely'",
        "definitely",
    ),
    (
        re.compile(r"\boccured\b", re.IGNORECASE),
        "Misspelling of 'occurred'",
        "occurred",
    ),
    (
        re.compile(r"\brecieve\b", re.IGNORECASE),
        "Misspelling of 'receive'",
        "receive",
    ),
    (
        re.compile(r"\bseperate\b", re.IGNORECASE),
        "Misspelling of 'separate'",
        "separate",
    ),
    (
        re.compile(r"\boccasion(?:al)?ly\b"),
        "Misspelling of 'occasionally'",
        "occasionally",
    ),
    (
        re.compile(r"\buntill?\b(?!$)", re.IGNORECASE),
        "Misspelling of 'until'",
        "until",
    ),
    (
        re.compile(r"\bneccessary\b", re.IGNORECASE),
        "Misspelling of 'necessary'",
        "necessary",
    ),
    (
        re.compile(r"\baccommodate\b"),
        # This one is correct; skip — we only flag the misspelling
        "",
        "",
    ),
    (
        re.compile(r"\baccomodate\b", re.IGNORECASE),
        "Misspelling of 'accommodate'",
        "accommodate",
    ),
    (
        re.compile(r"\bwich\b", re.IGNORECASE),
        "Misspelling of 'which'",
        "which",
    ),
    (
        re.compile(r"\bteh\b", re.IGNORECASE),
        "Misspelling of 'the'",
        "the",
    ),
]


def _check_grammar(content: str) -> dict[str, Any]:
    """Run rule-based grammar checks and return issues with positions.

    Returns a dict with:
      - status: "passed" if no issues, "issues_found" otherwise
      - issues: list of dicts each with type, message, position, length, suggestion
      - issue_count: total number of issues found
    """
    if not content or not content.strip():
        return {"status": "passed", "issues": [], "issue_count": 0}

    issues: list[dict[str, Any]] = []

    # --- Rule 1: Double spaces (outside of line-leading indentation) ---
    for match in re.finditer(r"(?<=\S)  +", content):
        issues.append(
            {
                "type": "whitespace",
                "message": "Multiple consecutive spaces",
                "position": match.start(),
                "length": len(match.group()),
                "suggestion": " ",
                "context": _excerpt(content, match.start(), match.end()),
            }
        )

    # --- Rule 2: Missing capitalization after sentence-ending punctuation ---
    # Matches ". <lowercase>" but not inside abbreviations like "e.g." or "Dr."
    for match in re.finditer(r"([.!?])\s+([a-z])", content):
        # Skip common abbreviations that precede the period
        pre_text = content[max(0, match.start() - 5) : match.start()]
        if re.search(r"\b(?:Mr|Mrs|Ms|Dr|Prof|Jr|Sr|St|vs|etc|e\.g|i\.e|a\.m|p\.m)\s*$", pre_text, re.IGNORECASE):
            continue
        issues.append(
            {
                "type": "capitalization",
                "message": f"Sentence after '{match.group(1)}' should start with a capital letter",
                "position": match.start(2),
                "length": 1,
                "suggestion": match.group(2).upper(),
                "context": _excerpt(content, match.start(), match.end()),
            }
        )

    # --- Rule 3: Repeated words (e.g., "the the") ---
    for match in re.finditer(r"\b(\w+)\s+\1\b", content, re.IGNORECASE):
        word = match.group(1).lower()
        # Skip intentional repetitions common in prose (e.g., "had had", "that that")
        if word in {"had", "that", "very", "so", "no", "bye"}:
            continue
        issues.append(
            {
                "type": "repeated_word",
                "message": f"Repeated word: '{match.group(1)}'",
                "position": match.start(),
                "length": len(match.group()),
                "suggestion": match.group(1),
                "context": _excerpt(content, match.start(), match.end()),
            }
        )

    # --- Rule 4: Missing punctuation at end of paragraph/sentence ---
    # Split into paragraphs and check if non-empty ones end without terminal punctuation
    paragraphs = content.split("\n")
    offset = 0
    for para in paragraphs:
        stripped = para.rstrip()
        if stripped and len(stripped) > 20:  # Only flag substantial lines
            # Skip lines that look like headings, list items, or dialogue tags
            if not re.match(r"^[\s]*[-*#>\d]", stripped):
                if not re.search(r'[.!?"\'\u2019\u201D)\]]\s*$', stripped):
                    end_pos = offset + len(stripped) - 1
                    issues.append(
                        {
                            "type": "punctuation",
                            "message": "Paragraph/sentence may be missing ending punctuation",
                            "position": end_pos,
                            "length": 1,
                            "suggestion": ".",
                            "context": _excerpt(content, max(0, end_pos - 30), end_pos + 1),
                        }
                    )
        offset += len(para) + 1  # +1 for the newline

    # --- Rule 5: Confused words and common misspellings ---
    for pattern, description, suggestion in _CONFUSED_WORDS:
        if not description:  # Skip entries with no error message (correct spellings)
            continue
        for match in pattern.finditer(content):
            issues.append(
                {
                    "type": "confused_word",
                    "message": description,
                    "position": match.start(),
                    "length": len(match.group()),
                    "suggestion": suggestion,
                    "context": _excerpt(content, match.start(), match.end()),
                }
            )

    # Sort issues by position for consistent output
    issues.sort(key=lambda x: x["position"])

    status = "passed" if not issues else "issues_found"
    return {"status": status, "issues": issues, "issue_count": len(issues)}


def _excerpt(text: str, start: int, end: int, margin: int = 20) -> str:
    """Return a short excerpt of text around a match for context."""
    ctx_start = max(0, start - margin)
    ctx_end = min(len(text), end + margin)
    excerpt = text[ctx_start:ctx_end]
    prefix = "..." if ctx_start > 0 else ""
    suffix = "..." if ctx_end < len(text) else ""
    return f"{prefix}{excerpt}{suffix}"


# ---------------------------------------------------------------------------
# Quality checks
# ---------------------------------------------------------------------------


def _run_quality_checks(content: str, checks: list[str]) -> dict[str, Any]:
    """Run requested quality checks on the generated content."""
    results: dict[str, Any] = {}
    if "readability" in checks:
        metrics = analyze_readability(content)
        results["readability"] = {
            "flesch_kincaid_grade": metrics.flesch_kincaid_grade,
            "flesch_reading_ease": metrics.flesch_reading_ease,
            "gunning_fog": metrics.gunning_fog,
            "reading_level": metrics.reading_level,
        }
    if "word_count" in checks:
        word_count = len(content.split())
        results["word_count"] = word_count
    if "grammar" in checks:
        results["grammar"] = _check_grammar(content)
    return results


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------


def build_messages(request: GenerateRequest) -> list[dict[str, str]]:
    """Build LLM message list from a GenerateRequest."""
    context = {**request.context, "instructions": request.instructions}
    system_msg, user_msg = get_prompt(request.generation_type.value, context)
    return [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg},
    ]


def resolve_model(preference: str) -> str:
    """Map a model preference enum to a concrete model identifier."""
    mapping = {
        "auto": settings.DEFAULT_LLM_MODEL,
        "claude": "claude-sonnet-4-5-20250929",
        "gpt4": "gpt-4o",
        "gemini": "gemini-1.5-pro",
    }
    return mapping.get(preference, settings.DEFAULT_LLM_MODEL)


# ---------------------------------------------------------------------------
# Streaming generator (SSE)
# ---------------------------------------------------------------------------


async def generate_stream(request: GenerateRequest) -> AsyncGenerator[str, None]:
    """Yield SSE-formatted events for a streaming generation request.

    Event types:
      - event:token   -> incremental text chunks
      - event:quality -> quality check results (after generation)
      - event:complete -> final metadata
    """
    request_id = uuid.uuid4()
    messages = build_messages(request)
    model = resolve_model(request.model_preference.value)
    collected_content = ""
    tokens_used = 0
    llm_meta: dict[str, Any] = {}
    task_type = task_type_for_generation(request.generation_type.value)

    # Stream tokens from the LLM
    try:
        async for chunk in _call_llm_stream(messages, model, task_type=task_type, meta=llm_meta):
            collected_content += chunk
            tokens_used += 1  # approximate token count by chunk count
            yield f"event: token\ndata: {json.dumps({'text': chunk})}\n\n"
    except (ConnectionError, TimeoutError, ValueError, AppException) as exc:
        logger.error("Stream generation failed: %s", exc, exc_info=True)
        yield f"event: error\ndata: {json.dumps({'error': client_error_text(exc)})}\n\n"
        return

    # Quality checks
    if request.quality_checks:
        quality_results = _run_quality_checks(collected_content, request.quality_checks)
        yield f"event: quality\ndata: {json.dumps(quality_results)}\n\n"
    else:
        quality_results = {}

    # Complete event
    complete_payload = {
        "request_id": str(request_id),
        "generation_type": request.generation_type.value,
        "content": collected_content,
        "tokens_used": tokens_used,
        "quality_results": quality_results,
        "model_used": llm_meta.get("model_id", model),
        "created_at": datetime.now(UTC).isoformat(),
    }
    yield f"event: complete\ndata: {json.dumps(complete_payload)}\n\n"


# ---------------------------------------------------------------------------
# Non-streaming generation
# ---------------------------------------------------------------------------


async def generate_sync(request: GenerateRequest) -> GenerateResponse:
    """Generate content without streaming; returns complete response."""
    request_id = uuid.uuid4()
    messages = build_messages(request)
    model = resolve_model(request.model_preference.value)

    llm_meta: dict[str, Any] = {}
    task_type = task_type_for_generation(request.generation_type.value)
    content = await _call_llm(messages, model, task_type=task_type, meta=llm_meta)
    quality_results = _run_quality_checks(content, request.quality_checks) if request.quality_checks else {}

    return GenerateResponse(
        request_id=request_id,
        generation_type=request.generation_type,
        content=content,
        tokens_used=len(content.split()),
        quality_results=quality_results,
        model_used=llm_meta.get("model_id", model),
        created_at=datetime.now(UTC),
    )


# ===========================================================================
# Action-based generation (6-action Writing Studio)
# ===========================================================================


def build_action_messages(request: ActionGenerateRequest) -> list[dict[str, str]]:
    """Build LLM message list from an ActionGenerateRequest.

    Extracts all relevant fields from the request and passes them as
    a context dict to the action-specific prompt builder.
    """
    # Map the WritingAction enum value to its string key.
    # WritingAction.continue_ has value "continue", which is what
    # the ACTION_PROMPT_REGISTRY expects.
    action_key = request.action.value

    context = {
        "instruction": request.instruction,
        "selected_text": request.selected_text,
        "context_before": request.context_before,
        "context_after": request.context_after,
        "chapter_outline": request.chapter_outline,
        "previous_content": request.previous_content,
        "style_profile": request.style_profile,
        "tone": request.tone,
        "length": request.length,
        "genre": request.genre,
    }

    system_msg, user_msg = get_action_prompt(action_key, context)
    return [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg},
    ]


# ---------------------------------------------------------------------------
# Action-based SSE streaming
# ---------------------------------------------------------------------------


async def action_generate_stream(
    request: ActionGenerateRequest,
) -> AsyncGenerator[str, None]:
    """Yield SSE-formatted events for a 6-action writing generation request.

    Emits events in the format expected by the Writing Studio frontend:
      data: {"type": "token", "content": "word "}
      data: {"type": "complete", "content": "full text", "word_count": 123}

    Also emits quality and error events when applicable.
    """
    request_id = uuid.uuid4()
    messages = build_action_messages(request)
    model = resolve_model(request.model_preference.value)
    collected_content = ""
    tokens_used = 0
    llm_meta: dict[str, Any] = {}
    task_type = task_type_for_action(request.action.value)

    logger.info(
        "Action stream started: action=%s project=%s model=%s",
        request.action.value,
        request.project_id,
        model,
    )

    # Stream tokens from the LLM
    try:
        async for chunk in _call_llm_stream(messages, model, task_type=task_type, meta=llm_meta):
            collected_content += chunk
            tokens_used += 1  # approximate token count by chunk count
            # Emit token event in the specified SSE format
            yield _sse_data({"type": "token", "content": chunk})
    except (ConnectionError, TimeoutError, ValueError, AppException) as exc:
        logger.error(
            "Action stream generation failed: action=%s error=%s",
            request.action.value,
            exc,
            exc_info=True,
        )
        yield _sse_data({"type": "error", "error": client_error_text(exc)})
        return

    word_count = len(collected_content.split())

    # Optional quality checks
    quality_results: dict[str, Any] = {}
    if request.quality_checks:
        quality_results = _run_quality_checks(collected_content, request.quality_checks)
        yield _sse_data({"type": "quality", **quality_results})

    # Complete event with full content and metadata
    complete_payload = {
        "type": "complete",
        "content": collected_content,
        "word_count": word_count,
        "request_id": str(request_id),
        "action": request.action.value,
        "tokens_used": tokens_used,
        "model_used": llm_meta.get("model_id", model),
        "quality_results": quality_results,
        "created_at": datetime.now(UTC).isoformat(),
    }
    yield _sse_data(complete_payload)

    logger.info(
        "Action stream complete: action=%s words=%d tokens=%d",
        request.action.value,
        word_count,
        tokens_used,
    )


# ---------------------------------------------------------------------------
# Action-based non-streaming generation
# ---------------------------------------------------------------------------


async def action_generate_sync(
    request: ActionGenerateRequest,
) -> ActionGenerateResponse:
    """Generate content for a writing action without streaming.

    Returns a complete ActionGenerateResponse.
    """
    request_id = uuid.uuid4()
    messages = build_action_messages(request)
    model = resolve_model(request.model_preference.value)

    logger.info(
        "Action sync started: action=%s project=%s model=%s",
        request.action.value,
        request.project_id,
        model,
    )

    llm_meta: dict[str, Any] = {}
    task_type = task_type_for_action(request.action.value)
    content = await _call_llm(messages, model, task_type=task_type, meta=llm_meta)
    word_count = len(content.split())
    quality_results = _run_quality_checks(content, request.quality_checks) if request.quality_checks else {}

    logger.info(
        "Action sync complete: action=%s words=%d",
        request.action.value,
        word_count,
    )

    return ActionGenerateResponse(
        request_id=request_id,
        action=request.action,
        content=content,
        word_count=word_count,
        tokens_used=word_count,  # approximate
        quality_results=quality_results,
        model_used=llm_meta.get("model_id", model),
        created_at=datetime.now(UTC),
    )


# ---------------------------------------------------------------------------
# SSE formatting helper
# ---------------------------------------------------------------------------


def _sse_data(payload: dict[str, Any]) -> str:
    """Format a payload dict as an SSE data line.

    Returns: 'data: {"type": "token", "content": "..."}\n\n'
    """
    return f"data: {json.dumps(payload)}\n\n"


# ---------------------------------------------------------------------------
# LLM integration: through the orchestration factory (P-21)
# ---------------------------------------------------------------------------
#
# This module used to build its own ``anthropic.AsyncAnthropic`` /
# ``openai.AsyncOpenAI`` clients. Those calls skipped the orchestration layer:
# no routing table, no fallback chain, no budget check and no cost record, so
# Writing Studio spend was invisible to the org's budget. Every call now gets
# its providers from ``llm_orchestration.factory.get_llm_service`` and runs
# through ``LLMOrchestrationService``.
#
# Cost: the non-streaming path passes the org to ``complete()``, which records
# the usage with the provider's token counts. The streaming path does NOT pass
# the org to ``complete_stream()``: the orchestrator's stream path records
# every stream as 0 input / 0 output tokens ($0). Instead this module sums the
# token counts the chunks carry (estimating from characters when a provider
# reports none) and records them through the public ``CostTracker`` API once
# the stream ends. When the orchestrator records real stream tokens, pass the
# org to ``complete_stream()`` and drop ``_record_stream_usage``.

DEFAULT_TASK_TYPE = "long_form_writing"

# Short-form outputs route to the blurb chain (Sonnet, then GPT-4o); everything
# else is long-form prose (Opus, then Sonnet).
_GENERATION_TASK_TYPES: dict[str, str] = {
    "blurb": "blurb_ad_copy",
    "title_suggestions": "blurb_ad_copy",
}
_ACTION_TASK_TYPES: dict[str, str] = {
    "ideas": "blurb_ad_copy",
}


class LLMBudgetExceededError(AppException):
    """The org's monthly AI budget is spent (429)."""

    def __init__(self) -> None:
        super().__init__(
            status_code=429,
            code="LLM_BUDGET_EXCEEDED",
            message="AI generation is paused: this organization's monthly AI budget has been reached.",
        )


def task_type_for_generation(generation_type: str) -> str:
    """Orchestration task type for a /generate generation type."""
    return _GENERATION_TASK_TYPES.get(generation_type, DEFAULT_TASK_TYPE)


def task_type_for_action(action: str) -> str:
    """Orchestration task type for a Writing Studio action."""
    return _ACTION_TASK_TYPES.get(action, DEFAULT_TASK_TYPE)


def _split_messages(messages: list[dict[str, str]]) -> tuple[str, str]:
    """Return (system prompt, user prompt) from a chat-style message list."""
    system_parts: list[str] = []
    prompt_parts: list[str] = []
    for msg in messages:
        if msg["role"] == "system":
            system_parts.append(msg["content"])
        else:
            prompt_parts.append(msg["content"])
    return "\n\n".join(system_parts), "\n\n".join(prompt_parts)


def _current_org_id() -> str | None:
    """The org of the request being served (set by get_current_user), if any."""
    from app.core.tenant import get_current_org

    org = get_current_org()
    return str(org) if org is not None else None


def _orchestration_service() -> Any:
    """An LLMOrchestrationService from the shared factory, or LLMUnavailableError (503)."""
    ensure_llm_available()
    from app.modules.llm_orchestration.factory import LLMProviderNotConfiguredError, get_llm_service

    try:
        return get_llm_service()
    except LLMProviderNotConfiguredError as exc:
        raise LLMUnavailableError() from exc
    except ImportError as exc:
        # A key is set for a provider whose SDK is not installed.
        raise LLMUnavailableError(
            f"AI generation is unavailable: the LLM provider SDK is not installed ({exc.name})."
        ) from exc


def _cost_tracker() -> Any:
    """The cost tracker stream usage is recorded through."""
    from app.modules.llm_orchestration.cost_tracker import CostTracker

    return CostTracker()


def _ensure_servable(service: Any, task_type: str) -> None:
    if not service.can_serve(task_type):
        configured = ", ".join(sorted(p.value for p in service.registered_providers)) or "none"
        raise LLMUnavailableError(
            f"AI generation is unavailable for '{task_type}': no configured LLM provider serves "
            f"its models (configured: {configured}). Set ANTHROPIC_API_KEY in the server environment."
        )


def _estimate_tokens(text: str) -> int:
    """Rough token count (~4 characters per token) for providers that report none."""
    return max(1, len(text) // 4) if text else 0


def _completion_request(messages: list[dict[str, str]], task_type: str, org_id: str | None) -> Any:
    from app.modules.llm_orchestration.schemas import CompletionRequest, TaskTypeEnum

    system_prompt, prompt = _split_messages(messages)
    return CompletionRequest(
        task_type=TaskTypeEnum(task_type),
        prompt=prompt,
        system_prompt=system_prompt or None,
        org_id=org_id,
    )


async def _record_stream_usage(
    org_id: str,
    model_id: str,
    task_type: str,
    request: Any,
    content: str,
    input_tokens: int,
    output_tokens: int,
) -> None:
    if not input_tokens:
        input_tokens = _estimate_tokens(f"{request.system_prompt or ''}{request.prompt}")
    if not output_tokens:
        output_tokens = _estimate_tokens(content)
    await _cost_tracker().record_usage(
        org_id=org_id,
        model_id=model_id,
        task_type=task_type,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


async def _call_llm_stream(
    messages: list[dict[str, str]],
    model: str,
    *,
    task_type: str = DEFAULT_TASK_TYPE,
    meta: dict[str, Any] | None = None,
) -> AsyncGenerator[str, None]:
    """Stream text from the orchestration layer.

    *model* is the caller's preference; the orchestration routing table picks
    the model for *task_type* and the one used is written to ``meta["model_id"]``.

    Raises LLMUnavailableError (503) when no provider can serve the task,
    LLMBudgetExceededError (429) when the org's budget is spent and
    LLMProviderError (502) when every model fails. Provider failures propagate
    (``generate_stream`` turns them into an ``error`` event); they are never
    yielded as text the client could mistake for generated prose.
    """
    service = _orchestration_service()
    _ensure_servable(service, task_type)
    org_id = _current_org_id()
    if org_id and not _cost_tracker().check_budget(org_id):
        raise LLMBudgetExceededError()

    # org_id stays off the request: see the module note on stream cost.
    request = _completion_request(messages, task_type, org_id=None)
    parts: list[str] = []
    input_tokens = output_tokens = 0
    model_id = ""
    try:
        async for chunk in service.complete_stream(request):
            if chunk.finish_reason == "budget_exceeded":
                raise LLMBudgetExceededError()
            if chunk.finish_reason == "all_models_failed":
                raise LLMProviderError("every model in the routing chain failed")
            input_tokens += chunk.input_tokens or 0
            output_tokens += chunk.output_tokens or 0
            if chunk.model_id:
                model_id = chunk.model_id
            if chunk.delta:
                parts.append(chunk.delta)
                yield chunk.delta
    finally:
        if meta is not None and model_id:
            meta["model_id"] = model_id
        # Tokens streamed are tokens billed, even if the client went away.
        if org_id and model_id and parts:
            await _record_stream_usage(
                org_id, model_id, task_type, request, "".join(parts), input_tokens, output_tokens
            )


async def _call_llm(
    messages: list[dict[str, str]],
    model: str,
    *,
    task_type: str = DEFAULT_TASK_TYPE,
    meta: dict[str, Any] | None = None,
) -> str:
    """Non-streaming call through the orchestration layer. Returns the full text.

    The org's usage is recorded by the orchestrator. Raises LLMUnavailableError
    (503) when no provider is configured, LLMBudgetExceededError (429) when the
    budget is spent and LLMProviderError (502) when the providers fail --
    never an error string dressed up as generated content.
    """
    service = _orchestration_service()
    _ensure_servable(service, task_type)
    try:
        request = _completion_request(messages, task_type, org_id=_current_org_id())
        response = await service.complete(request)
    except (ConnectionError, TimeoutError, ValueError) as exc:
        logger.error("LLM call failed: %s", exc, exc_info=True)
        raise LLMProviderError(_failure_reason(exc)) from exc

    if not response.content or not response.content.strip():
        reason = (response.metadata or {}).get("error") or "no content returned"
        if reason == "monthly_budget_exceeded":
            raise LLMBudgetExceededError()
        logger.error("LLM call returned no content: task=%s reason=%s", task_type, reason)
        raise LLMProviderError(str(reason))

    if meta is not None:
        meta["model_id"] = response.model_id
    return str(response.content)
