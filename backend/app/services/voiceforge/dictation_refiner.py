"""Dictation Refinement Pipeline.

Transforms raw ASR (speech-to-text) transcripts into polished prose through
a multi-stage pipeline:

1. Punctuation Restoration — periods, commas, semicolons, etc.
2. Capitalization Fix — proper nouns, sentence starts
3. Filler Removal — "um", "uh", "like", "you know", false starts, repeats
4. Sentence Boundary Detection — split run-on dictation
5. Paragraph Structuring — group into logical paragraphs
6. Voice Command Extraction — "new paragraph" → actual break
7. Style Refinement — Style Cloning Engine to match author's voice

Stages 1-6 are handled by a single LLM call through the shared provider
factory (``llm_orchestration.factory.generate_text``). With no provider
configured (or if generation fails) the pipeline falls back to a regex cleanup
and says so in ``RefinedText.method`` / ``fallback_reason``.
Stage 7 optionally applies a style rewrite, also through the factory; when it
cannot run, the text is left unstyled and ``style_applied`` is False.
"""

from __future__ import annotations

import difflib
import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar

if TYPE_CHECKING:
    from app.modules.llm_orchestration.service import LLMOrchestrationService

logger = logging.getLogger(__name__)


@dataclass
class DiffSegment:
    """A segment of the diff between raw and refined text."""

    type: str  # 'added', 'removed', 'unchanged', 'changed'
    original_text: str
    new_text: str
    start_index: int = 0
    end_index: int = 0


@dataclass
class RefinedText:
    """Result of the dictation refinement pipeline."""

    raw_text: str
    refined_text: str
    diff: list[DiffSegment] = field(default_factory=list)
    style_match_score: float | None = None
    changes_summary: dict = field(default_factory=dict)
    # "llm" when an LLM provider did the cleanup, "regex_fallback" otherwise.
    method: str = "llm"
    # Why the regex fallback was used (None when method == "llm").
    fallback_reason: str | None = None
    style_applied: bool = False


METHOD_LLM = "llm"
METHOD_REGEX_FALLBACK = "regex_fallback"

FALLBACK_NOT_CONFIGURED = (
    "AI refinement is not configured on this server (no LLM API key), so only basic cleanup was applied: "
    "filler words, repeated words and spoken punctuation."
)
FALLBACK_GENERATION_FAILED = (
    "AI refinement failed for this request, so only basic cleanup was applied: "
    "filler words, repeated words and spoken punctuation."
)


class DictationRefiner:
    """Multi-stage dictation refinement pipeline.

    Uses the LLM Orchestrator for intelligent cleanup (stages 1-6) with a
    regex-based fallback, and optionally applies style refinement via the
    Style Cloning Engine (stage 7).
    """

    # Common filler words to remove in regex fallback
    FILLERS: ClassVar[list[str]] = [
        "um",
        "uh",
        "er",
        "ah",
        "like",
        "you know",
        "i mean",
        "sort of",
        "kind of",
        "basically",
    ]

    def __init__(self, service: LLMOrchestrationService | None = None) -> None:
        # None -> the factory builds a service from the configured API keys on
        # each call. Tests pass a service with fake providers.
        self._service = service

    async def refine_transcript(
        self,
        raw_text: str,
        style_profile_id: str | None = None,
    ) -> RefinedText:
        """Full refinement pipeline: clean up -> structure -> optionally style-match."""
        cleaned, method, fallback_reason = await self._llm_cleanup(raw_text)

        style_applied = False
        styled = cleaned
        if style_profile_id and method == METHOD_LLM:
            styled, style_applied = await self._apply_style(cleaned, style_profile_id)

        diff = self.diff_highlight(raw_text, styled)

        return RefinedText(
            raw_text=raw_text,
            refined_text=styled,
            diff=diff,
            # No style-match measurement exists; never report a made-up score.
            style_match_score=None,
            changes_summary=self._summarize_changes(raw_text, styled),
            method=method,
            fallback_reason=fallback_reason,
            style_applied=style_applied,
        )

    async def _generate(self, prompt: str, task_type, max_tokens: int) -> str:
        from app.modules.llm_orchestration.factory import generate_text

        return await generate_text(
            prompt,
            task_type=task_type,
            max_tokens=max_tokens,
            service=self._service,
        )

    async def _llm_cleanup(self, raw_text: str) -> tuple[str, str, str | None]:
        """Stages 1-6 through the LLM factory; regex fallback when it cannot run.

        Returns ``(text, method, fallback_reason)``.
        """
        from app.modules.llm_orchestration.factory import (
            LLMGenerationFailedError,
            LLMProviderNotConfiguredError,
        )
        from app.modules.llm_orchestration.schemas import TaskTypeEnum

        prompt = (
            "You are a transcription editor. Clean up this raw speech-to-text "
            "dictation:\n\n"
            "1. Add proper punctuation (periods, commas, question marks, etc.)\n"
            "2. Fix capitalization (sentence starts, proper nouns)\n"
            "3. Remove filler words (um, uh, like, you know, etc.) and false starts\n"
            "4. Split into proper sentences\n"
            "5. Group into logical paragraphs\n"
            '6. Convert spoken voice commands: "new paragraph" -> paragraph break, '
            '"period" -> "."\n'
            "7. Preserve the original meaning and content exactly\n\n"
            f"Raw dictation:\n{raw_text}\n\n"
            "Return ONLY the cleaned text, no explanation."
        )

        try:
            text = await self._generate(
                prompt,
                TaskTypeEnum.QUICK_EDITS_GRAMMAR,
                max(len(raw_text) * 2, 1024),
            )
            return text.strip(), METHOD_LLM, None
        except LLMProviderNotConfiguredError:
            logger.info("Dictation refinement: no LLM provider configured, using regex fallback")
            return self._regex_cleanup(raw_text), METHOD_REGEX_FALLBACK, FALLBACK_NOT_CONFIGURED
        except LLMGenerationFailedError as e:
            logger.warning("Dictation refinement: LLM generation failed, using regex fallback: %s", e)
            return self._regex_cleanup(raw_text), METHOD_REGEX_FALLBACK, FALLBACK_GENERATION_FAILED

    def _regex_cleanup(self, text: str) -> str:
        """Fallback regex-based cleanup when LLM is unavailable."""
        result = text

        # Remove fillers
        for filler in self.FILLERS:
            result = re.sub(
                rf"\b{re.escape(filler)}\b[,]?\s*",
                "",
                result,
                flags=re.IGNORECASE,
            )

        # Remove repeated words (e.g. "the the" → "the")
        result = re.sub(r"\b(\w+)\s+\1\b", r"\1", result)

        # Process voice commands before punctuation cleanup
        result = result.replace("new paragraph", "\n\n")
        result = result.replace("new line", "\n")

        # Spoken punctuation → actual punctuation
        result = re.sub(r"\bperiod\b", ".", result, flags=re.IGNORECASE)
        result = re.sub(r"\bcomma\b", ",", result, flags=re.IGNORECASE)
        result = re.sub(r"\bquestion mark\b", "?", result, flags=re.IGNORECASE)
        result = re.sub(r"\bexclamation point\b", "!", result, flags=re.IGNORECASE)

        # Collapse excess whitespace
        result = re.sub(r"[ \t]+", " ", result)
        # "store ." -> "store." (spoken punctuation leaves a space before it)
        result = re.sub(r" ([.,?!])", r"\1", result)

        # Capitalize sentence starts
        sentences = re.split(r"(?<=[.!?])\s+", result)
        result = " ".join(s.strip().capitalize() for s in sentences if s.strip())

        return result.strip()

    def restore_punctuation(self, raw_text: str) -> str:
        """Restore punctuation using simple heuristics (regex fallback)."""
        return self._regex_cleanup(raw_text)

    def remove_fillers(self, text: str) -> str:
        """Remove filler words from text."""
        result = text
        for filler in self.FILLERS:
            result = re.sub(
                rf"\b{re.escape(filler)}\b[,]?\s*",
                "",
                result,
                flags=re.IGNORECASE,
            )
        return re.sub(r"\s+", " ", result).strip()

    def structure_paragraphs(self, text: str) -> str:
        """Group sentences into logical paragraphs (~3-5 sentences each)."""
        sentences = re.split(r"(?<=[.!?])\s+", text)
        paragraphs: list[str] = []
        current: list[str] = []
        for sent in sentences:
            current.append(sent)
            if len(current) >= 4:
                paragraphs.append(" ".join(current))
                current = []
        if current:
            paragraphs.append(" ".join(current))
        return "\n\n".join(paragraphs)

    async def _apply_style(self, text: str, style_profile_id: str) -> tuple[str, bool]:
        """Stage 7 through the LLM factory. Returns ``(text, applied)``."""
        from app.modules.llm_orchestration.factory import (
            LLMGenerationFailedError,
            LLMProviderNotConfiguredError,
        )
        from app.modules.llm_orchestration.schemas import TaskTypeEnum

        prompt = (
            "You are a style editor. Rewrite the following text to match the "
            f"author's voice profile (profile ID: {style_profile_id}). "
            "Preserve all factual content and meaning. Only adjust tone, "
            "sentence structure, and word choice to match the target style.\n\n"
            f"Text:\n{text}\n\n"
            "Return ONLY the styled text, no explanation."
        )
        try:
            styled = await self._generate(
                prompt,
                TaskTypeEnum.STYLE_FINGERPRINTING,
                max(len(text) * 2, 1024),
            )
            return styled.strip(), True
        except (LLMProviderNotConfiguredError, LLMGenerationFailedError) as e:
            logger.warning("Style application unavailable, keeping unstyled text: %s", e)
            return text, False

    async def apply_style(self, text: str, style_profile_id: str) -> str:
        """Apply a style rewrite (stage 7); returns the text unchanged if it cannot run."""
        styled, _applied = await self._apply_style(text, style_profile_id)
        return styled

    def diff_highlight(self, raw_text: str, refined_text: str) -> list[DiffSegment]:
        """Generate diff segments between raw and refined text."""
        raw_words = raw_text.split()
        refined_words = refined_text.split()
        matcher = difflib.SequenceMatcher(None, raw_words, refined_words)
        segments: list[DiffSegment] = []

        for op, i1, i2, j1, j2 in matcher.get_opcodes():
            original = " ".join(raw_words[i1:i2])
            new = " ".join(refined_words[j1:j2])
            if op == "equal":
                segments.append(
                    DiffSegment(
                        type="unchanged",
                        original_text=original,
                        new_text=new,
                    )
                )
            elif op == "replace":
                segments.append(
                    DiffSegment(
                        type="changed",
                        original_text=original,
                        new_text=new,
                    )
                )
            elif op == "insert":
                segments.append(
                    DiffSegment(
                        type="added",
                        original_text="",
                        new_text=new,
                    )
                )
            elif op == "delete":
                segments.append(
                    DiffSegment(
                        type="removed",
                        original_text=original,
                        new_text="",
                    )
                )
        return segments

    def _summarize_changes(self, raw: str, refined: str) -> dict:
        """Produce a summary of what changed between raw and refined text."""
        raw_words = len(raw.split())
        refined_words = len(refined.split())
        return {
            "original_word_count": raw_words,
            "refined_word_count": refined_words,
            "words_removed": max(0, raw_words - refined_words),
            "words_added": max(0, refined_words - raw_words),
            "paragraphs": refined.count("\n\n") + 1,
        }
