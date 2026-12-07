"""Task executor for the Agent System.

Receives a task, checks permissions and budgets, retrieves knowledge-vault
context, executes via the LLM orchestrator, quality checks the result, and
records the outcome (output, real tokens and cost, budget spend, audit, and
an ``agent.task.completed`` / ``agent.task.failed`` platform event).

Providers come from ``llm_orchestration.factory.build_default_providers``: a
provider exists only when its API key is really configured. With none, the
task fails with "AI generation is not configured" -- it never produces canned
output. Tests inject fake providers with ``TaskExecutor(db, providers=...)``.
"""

from __future__ import annotations

import logging
import os
import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import emit_event
from app.core.exceptions import AppException
from app.core.tenant import tenant_context
from app.modules.agent_system.audit import record_audit
from app.modules.agent_system.budgets import DbBudgetStore
from app.modules.agent_system.cancellation import (
    ACTIVE_TASK_STATUSES,
    cancel_task_if_active,
    is_org_stopped,
    task_should_stop,
    transition_task,
)
from app.modules.agent_system.governance import (
    BudgetExceeded,
    PermissionDenied,
    QualityBelowSLA,
    check_budget,
    check_permission,
    record_usage,
    requires_approval,
    validate_quality,
)
from app.modules.agent_system.knowledge_context import build_knowledge_context
from app.modules.agent_system.models import (
    Agent,
    AgentTask,
    AgentType,
    AuditAction,
    TaskStatus,
)
from app.modules.llm_orchestration.cache import SemanticCache
from app.modules.llm_orchestration.cost_tracker import CostTracker
from app.modules.llm_orchestration.factory import (
    LLMGenerationFailedError,
    LLMProviderNotConfiguredError,
    build_default_providers,
)
from app.modules.llm_orchestration.orchestrator import (
    GenerationOptions,
    GenerationResult,
    LLMOrchestrator,
)
from app.modules.llm_orchestration.providers.base import BaseLLMProvider
from app.modules.llm_orchestration.quality import QualityAssurance
from app.modules.llm_orchestration.router_config import (
    ROUTING_TABLE,
    ModelID,
    ModelRoute,
    ModelRouter,
    ProviderName,
    TaskType,
)

AGENT_QUALITY_WEIGHT = float(os.environ.get("AGENT_QUALITY_WEIGHT", "0.5"))
AGENT_SPEED_WEIGHT = float(os.environ.get("AGENT_SPEED_WEIGHT", "0.25"))
AGENT_COST_WEIGHT = float(os.environ.get("AGENT_COST_WEIGHT", "0.25"))

# Rough prompt-size estimate used for the pre-call cost estimate.
_CHARS_PER_TOKEN = 4


logger = logging.getLogger(__name__)

# Mapping from AgentType to the orchestrator's TaskType so that the model
# router picks an appropriate model chain for each kind of agent work.
_AGENT_TYPE_TO_TASK_TYPE: dict[AgentType, TaskType] = {
    AgentType.RESEARCH: TaskType.MARKET_ANALYSIS,
    AgentType.WRITING_ASSISTANT: TaskType.LONG_FORM_WRITING,
    AgentType.EDITOR: TaskType.QUICK_EDITS_GRAMMAR,
    AgentType.MARKETING_COPY: TaskType.BLURB_AD_COPY,
}
_DEFAULT_TASK_TYPE = TaskType.MARKET_ANALYSIS


def _task_type_for(agent_type: AgentType | None) -> TaskType:
    if agent_type is None:
        return _DEFAULT_TASK_TYPE
    return _AGENT_TYPE_TO_TASK_TYPE.get(agent_type, _DEFAULT_TASK_TYPE)


def _router_for(model_id: str | None, task_type: TaskType, max_tokens: int) -> ModelRouter:
    """A router whose chain for ``task_type`` starts with the agent's own model.

    The agent's configured model is honoured when the orchestration layer
    knows it (``ModelID``); the task type's usual chain follows as fallbacks.
    An unknown or retired id (e.g. an old dated one) falls back to the usual
    chain, and says so in the log.
    """
    base = ROUTING_TABLE[task_type]
    chain = [base.primary, *base.fallbacks]
    try:
        preferred = ModelID(model_id) if model_id else None
    except ValueError:
        logger.warning("Agent model %r is not a known model id; using the %s chain", model_id, task_type.value)
        preferred = None
    if preferred is not None:
        chain = [preferred, *[m for m in chain if m != preferred]]
    route = ModelRoute(primary=chain[0], fallbacks=chain[1:], max_tokens=max_tokens, cache_ttl_seconds=0)
    return ModelRouter({**ROUTING_TABLE, task_type: route})


def _get_orchestrator(
    providers: dict[ProviderName, BaseLLMProvider],
    router: ModelRouter,
    cost_tracker: CostTracker | None = None,
) -> LLMOrchestrator:
    """Build an orchestrator over the factory-built providers (fresh per run)."""
    return LLMOrchestrator(
        providers=providers,
        router=router,
        cache=SemanticCache(),
        cost_tracker=cost_tracker or CostTracker(),
        quality=QualityAssurance(),
    )


def estimate_cost(
    model_id: str | None,
    agent_type: AgentType | None,
    prompt: str,
    max_tokens: int,
    system_prompt: str | None = None,
) -> float:
    """Upper-bound USD estimate for one call: the prompt plus ``max_tokens`` of output."""
    task_type = _task_type_for(agent_type)
    primary = _router_for(model_id, task_type, max_tokens).get_primary_model(task_type).value
    input_tokens = (len(prompt) + len(system_prompt or "")) // _CHARS_PER_TOKEN + 1
    return CostTracker().calculate_cost(primary, input_tokens, max_tokens)


# ---------------------------------------------------------------------------
# LLM execution via the orchestration layer
# ---------------------------------------------------------------------------


async def _call_llm(
    model_id: str,
    system_prompt: str | None,
    user_prompt: str,
    max_tokens: int = 4096,
    temperature: float = 0.7,
    *,
    agent_type: AgentType | None = None,
    providers: dict[ProviderName, BaseLLMProvider] | None = None,
    cost_tracker: CostTracker | None = None,
    org_id: uuid.UUID | str | None = None,
) -> dict[str, Any]:
    """Execute an LLM request through the orchestration layer.

    ``providers`` defaults to the factory's (one per configured API key).
    With a ``cost_tracker`` and ``org_id`` the orchestrator checks the org's
    budget and records the real cost through the tracker (persisted when the
    tracker has a budget store).

    Returns a dict with keys: text, tokens_used, input_tokens, output_tokens,
    cost_usd, model. Raises ``LLMProviderNotConfiguredError`` when no provider
    can serve the request, ``BudgetExceeded`` when the org budget refuses it,
    and ``LLMGenerationFailedError`` when every model failed.
    """
    available = providers if providers is not None else build_default_providers()
    if not available:
        raise LLMProviderNotConfiguredError()

    task_type = _task_type_for(agent_type)
    orchestrator = _get_orchestrator(available, _router_for(model_id, task_type, max_tokens), cost_tracker)
    if not orchestrator.can_serve(task_type.value):
        raise LLMProviderNotConfiguredError(
            f"No configured LLM provider serves the models for '{task_type.value}' agent tasks."
        )

    options = GenerationOptions(
        temperature=temperature,
        max_tokens=max_tokens,
        system_prompt=system_prompt,
        # Every run is a fresh generation with its own real cost; a cached
        # answer would be billed $0 and returned for a different task.
        skip_cache=True,
        # The orchestrator's quality escalation re-runs on the next model but
        # bills only the last attempt; the executor scores quality itself.
        skip_quality_check=True,
        org_id=str(org_id) if (org_id is not None and cost_tracker is not None) else None,
    )
    result: GenerationResult = await orchestrator.generate(
        task_type=task_type.value,
        prompt=user_prompt,
        options=options,
    )
    if not result.succeeded:
        error = result.metadata.get("error", "unknown")
        if error == "monthly_budget_exceeded":
            raise BudgetExceeded("Organization monthly agent budget exhausted")
        raise LLMGenerationFailedError(str(error))

    return {
        "text": result.content,
        "tokens_used": result.total_tokens,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "cost_usd": result.cost_usd,
        "model": result.model_id or model_id,
    }


# ---------------------------------------------------------------------------
# Quality evaluation via heuristics
# ---------------------------------------------------------------------------


async def _compute_quality_score(
    output_text: str,
    *,
    expected_min_words: int = 50,
    keywords: list[str] | None = None,
) -> float:
    """Evaluate the quality of LLM output using deterministic heuristics.

    Scoring dimensions (each contributes to the final 0.0-1.0 score):
      - Length adequacy:   is the output long enough relative to expectations?
      - Sentence structure: does it contain well-formed sentences?
      - Vocabulary richness: type-token ratio as a proxy for coherence.
      - Formatting signals:  presence of paragraphs, lists, or headings.
      - Keyword relevance:   overlap with expected keywords (when provided).

    Returns a float between 0.0 and 1.0.
    """
    if not output_text or not output_text.strip():
        return 0.0

    text = output_text.strip()
    words = re.findall(r"[a-zA-Z']+", text)
    word_count = len(words)

    if word_count < 5:
        return 0.05

    # --- 1. Length adequacy (0.0 - 1.0), weight 0.30 ---
    # Ramp linearly up to the expected minimum, then cap at 1.0 for
    # outputs up to 4x the minimum (very long isn't necessarily better).
    length_score = 1.0 if word_count >= expected_min_words else word_count / expected_min_words
    # Slight penalty for extremely short outputs even relative to minimum
    if word_count < 20:
        length_score *= 0.6

    # --- 2. Sentence structure (0.0 - 1.0), weight 0.25 ---
    sentences = [s.strip() for s in re.split(r"[.!?]+", text) if s.strip()]
    sentence_count = len(sentences)
    if sentence_count == 0:
        structure_score = 0.1
    else:
        avg_sentence_len = word_count / sentence_count
        # Ideal average sentence length is 10-25 words
        if 10 <= avg_sentence_len <= 25:
            structure_score = 1.0
        elif 5 <= avg_sentence_len < 10 or 25 < avg_sentence_len <= 40:
            structure_score = 0.7
        else:
            structure_score = 0.4

    # --- 3. Vocabulary richness / coherence (0.0 - 1.0), weight 0.20 ---
    unique_words = {w.lower() for w in words}
    if word_count > 0:
        ttr = len(unique_words) / word_count  # type-token ratio
    else:
        ttr = 0.0
    # A TTR between 0.3 and 0.8 is typical for well-written prose
    if 0.3 <= ttr <= 0.8:
        vocab_score = 1.0
    elif 0.2 <= ttr < 0.3 or 0.8 < ttr <= 0.95:
        vocab_score = 0.7
    else:
        vocab_score = 0.4

    # --- 4. Formatting signals (0.0 - 1.0), weight 0.10 ---
    formatting_score = AGENT_QUALITY_WEIGHT  # baseline
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    if len(paragraphs) > 1:
        formatting_score += 0.2  # multi-paragraph structure
    if re.search(r"(?m)^[-*]\s", text):
        formatting_score += 0.15  # bullet/list items
    if re.search(r"(?m)^#{1,6}\s", text):
        formatting_score += 0.15  # markdown headings
    formatting_score = min(formatting_score, 1.0)

    # --- 5. Keyword relevance (0.0 - 1.0), weight 0.15 ---
    if keywords:
        text_lower = text.lower()
        matched = sum(1 for kw in keywords if kw.lower() in text_lower)
        keyword_score = matched / len(keywords) if keywords else AGENT_COST_WEIGHT
    else:
        # No keywords supplied -- assume neutral (full marks)
        keyword_score = 1.0

    # --- Weighted combination ---
    score = (
        0.30 * length_score
        + AGENT_SPEED_WEIGHT * structure_score
        + 0.20 * vocab_score
        + 0.10 * formatting_score
        + 0.15 * keyword_score
    )

    # Clamp to [0.0, 1.0]
    return max(0.0, min(1.0, round(score, 4)))


# ---------------------------------------------------------------------------
# Main executor
# ---------------------------------------------------------------------------


class TaskExecutor:
    """Orchestrates the end-to-end lifecycle of a single agent task."""

    def __init__(
        self,
        db: AsyncSession,
        *,
        providers: dict[ProviderName, BaseLLMProvider] | None = None,
    ):
        self.db = db
        # None = the factory's providers (built per run, from configured keys).
        self._providers = providers

    async def execute(
        self,
        task: AgentTask,
        *,
        user_role: str = "viewer",
        ip_address: str | None = None,
    ) -> AgentTask:
        """Execute a task through the full pipeline.

        1. Load agent
        2. Check permissions
        3. Check budgets (per-agent, then the persisted org monthly/per-task budget)
        4. Retrieve knowledge-vault context (best-effort)
        5. Run LLM (cost recorded against the org budget by the cost tracker)
        6. Quality check
        7. Determine status (awaiting_approval vs completed)
        8. Record usage, audit, and the platform event

        Cancellation is cooperative: the task row and the org kill switch are
        re-read before the LLM call and before the result is recorded, and
        every status write is conditional on the task still being RUNNING, so
        a task cancelled while this runs ends -- and stays -- CANCELLED.

        The run is scoped to the task's organization (``tenant_context``), so
        it behaves the same from a Celery worker, a request or a script.
        """
        with tenant_context(task.org_id):
            return await self._execute(task, user_role=user_role, ip_address=ip_address)

    async def _execute(self, task: AgentTask, *, user_role: str, ip_address: str | None) -> AgentTask:
        agent = await self._load_agent(task.agent_id)

        if await is_org_stopped(self.db, task.org_id):
            await cancel_task_if_active(self.db, task)
            return task

        # Mark as running -- never out of CANCELLED (or any terminal status).
        started = await transition_task(
            self.db,
            task,
            TaskStatus.RUNNING,
            from_statuses=ACTIVE_TASK_STATUSES,
            started_at=datetime.now(UTC),
        )
        if not started:
            return task

        await record_audit(
            self.db,
            org_id=task.org_id,
            action=AuditAction.TASK_STARTED,
            actor_id=task.created_by,
            actor_type="system",
            resource_type="agent_task",
            resource_id=task.id,
            details={"agent_id": str(task.agent_id)},
            ip_address=ip_address,
        )

        try:
            # 1. Permission check
            # Draft-only and suggest agents are allowed to execute but need
            # approval afterward, so only enforce execute_auto for autonomous
            # agents.
            if not requires_approval(agent):
                check_permission(agent, "execute_auto", user_role=user_role)
            else:
                check_permission(agent, "approve", user_role=user_role)

            max_tokens = self._max_tokens(task, agent)

            # 2. Knowledge-vault context, then the prompt
            base_prompt = self._build_prompt(task)
            knowledge, knowledge_hits = await build_knowledge_context(self.db, task.org_id, self._knowledge_query(task))
            user_prompt = f"{base_prompt}\n\n{knowledge}" if knowledge else base_prompt

            # 3. Budget checks: per-agent limits, then the persisted org budget.
            estimated_cost = estimate_cost(
                agent.model_id, agent.agent_type, user_prompt, max_tokens, agent.system_prompt
            )
            await check_budget(self.db, agent, max_tokens, estimated_cost)
            tracker = CostTracker(budget_store=DbBudgetStore(self.db))
            await tracker.refresh_budget(str(task.org_id))
            refusal = tracker.budget_refusal(str(task.org_id), estimated_cost)
            if refusal is not None:
                raise BudgetExceeded(refusal)

            # Checkpoint: do not spend tokens on a task that has been stopped.
            if await task_should_stop(self.db, task):
                await cancel_task_if_active(self.db, task)
                await self.db.flush()
                return task

            # Commit before the LLM call. The RUNNING write above holds the
            # task's row lock until this transaction ends; held across a call
            # that can take a minute, it blocks the emergency stop's UPDATE of
            # this row (and hides RUNNING from everyone else), so the stop
            # could neither land nor be seen by the checkpoint after the call.
            await self.db.commit()

            # 4. Call LLM
            llm_result = await _call_llm(
                model_id=agent.model_id,
                system_prompt=agent.system_prompt,
                user_prompt=user_prompt,
                max_tokens=max_tokens,
                temperature=agent.temperature,
                agent_type=agent.agent_type,
                providers=self._providers,
                cost_tracker=tracker,
                org_id=task.org_id,
            )

            # The tokens were spent whether or not the task survives. (The org
            # budget was charged by the cost tracker inside the call.)
            await record_usage(
                self.db,
                agent_id=agent.id,
                tokens_used=llm_result["tokens_used"],
                cost_usd=llm_result["cost_usd"],
            )

            # Checkpoint: stopped while the LLM was running -- keep CANCELLED,
            # do not record the output as a result.
            if await task_should_stop(self.db, task):
                await cancel_task_if_active(self.db, task)
                await self.db.flush()
                return task

            # 5. Record output
            output_data: dict[str, Any] = {
                "text": llm_result["text"],
                "model": llm_result["model"],
                "knowledge_hits": knowledge_hits,
            }

            # 6. Quality check
            # Extract keywords from the task title and input data for relevance scoring.
            quality_keywords: list[str] = []
            if task.title:
                quality_keywords.extend(w for w in task.title.split() if len(w) > 3)
            if task.input_data:
                kw_field = task.input_data.get("keywords")
                if isinstance(kw_field, list):
                    quality_keywords.extend(kw_field)

            # Set expected minimum word count based on the agent's max_tokens
            # (rough heuristic: ~0.75 words per token for English prose).
            expected_min_words = max(30, int(agent.max_tokens * 0.1))

            quality = await _compute_quality_score(
                llm_result["text"],
                expected_min_words=expected_min_words,
                keywords=quality_keywords or None,
            )

            final_status: TaskStatus | None = None
            try:
                threshold = (agent.config or {}).get("quality_threshold", 0.7)
                validate_quality(quality, threshold=threshold)
            except QualityBelowSLA:
                logger.warning(
                    "Task %s quality score %.2f below threshold %.2f — routing to approval",
                    task.id,
                    quality,
                    threshold,
                )
                final_status = TaskStatus.AWAITING_APPROVAL
                output_data["quality_warning"] = f"Quality score {quality:.2f} below threshold {threshold:.2f}"

            # 7. Determine final status
            final_values: dict[str, Any] = {}
            if final_status is None:
                if requires_approval(agent):
                    final_status = TaskStatus.AWAITING_APPROVAL
                else:
                    final_status = TaskStatus.COMPLETED
                    final_values["completed_at"] = datetime.now(UTC)

            # Guarded write: matches no row if the task was cancelled meanwhile.
            if not await transition_task(self.db, task, final_status, **final_values):
                await self.db.flush()
                return task

            # Record the result now that the status write has won (and holds the row).
            task.output_data = output_data
            task.tokens_used = llm_result["tokens_used"]
            task.cost_usd = Decimal(str(round(float(llm_result["cost_usd"]), 6)))
            task.quality_score = quality

            # 8. Audit completion
            completion_action = (
                AuditAction.TASK_COMPLETED
                if task.status == TaskStatus.COMPLETED
                else AuditAction.TASK_STARTED  # still in progress (awaiting approval)
            )
            await record_audit(
                self.db,
                org_id=task.org_id,
                action=completion_action,
                actor_id=task.created_by,
                actor_type="system",
                resource_type="agent_task",
                resource_id=task.id,
                details={
                    "tokens_used": llm_result["tokens_used"],
                    "cost_usd": llm_result["cost_usd"],
                    "quality_score": quality,
                    "status": task.status.value,
                },
                ip_address=ip_address,
            )
            await self._emit(
                task,
                "agent.task.completed",
                {
                    "status": task.status.value,
                    "tokens_used": llm_result["tokens_used"],
                    "cost_usd": str(task.cost_usd),
                    "model": llm_result["model"],
                },
            )

        except PermissionDenied as exc:
            logger.warning("Task %s failed: permission denied — %s", task.id, exc.message)
            await self._fail(task, f"Permission denied: {exc.message}", exc.message, ip_address)

        except BudgetExceeded as exc:
            logger.warning("Task %s failed: budget exceeded — %s", task.id, exc.message)
            await self._fail(task, f"Budget exceeded: {exc.message}", exc.message, ip_address)

        except AppException as exc:
            # LLM not configured / generation failed (factory errors).
            logger.warning("Task %s failed: %s — %s", task.id, exc.code, exc.message)
            await self._fail(task, f"Execution error: {exc.message}", exc.message, ip_address)

        except (RuntimeError, ValueError, OSError) as exc:
            logger.error("Task %s failed with unexpected error: %s", task.id, exc, exc_info=True)
            await self._fail(task, f"Execution error: {exc!s}", str(exc), ip_address)

        await self.db.flush()
        return task

    async def _emit(self, task: AgentTask, event_type: str, payload: dict[str, Any]) -> None:
        """Record the platform event for a finished task (ids and figures, no content)."""
        await emit_event(
            self.db,
            task.org_id,
            event_type,
            {"task_id": str(task.id), "agent_id": str(task.agent_id), **payload},
        )

    @staticmethod
    def _max_tokens(task: AgentTask, agent: Agent) -> int:
        """The agent's max_tokens, lowered by the task's own max_tokens if it asks for less."""
        requested = (task.input_data or {}).get("max_tokens")
        if isinstance(requested, int) and 0 < requested < agent.max_tokens:
            return requested
        return agent.max_tokens

    @staticmethod
    def _knowledge_query(task: AgentTask) -> str:
        parts = [task.title or ""]
        if task.input_data and isinstance(task.input_data.get("instructions"), str):
            parts.append(task.input_data["instructions"])
        elif task.description:
            parts.append(task.description)
        return " ".join(parts)

    async def _fail(self, task: AgentTask, message: str, audit_error: str, ip_address: str | None) -> None:
        """Mark the task FAILED unless it was cancelled meanwhile (CANCELLED wins)."""
        failed = await transition_task(
            self.db,
            task,
            TaskStatus.FAILED,
            error_message=message,
            completed_at=datetime.now(UTC),
        )
        if failed:
            await self._audit_failure(task, audit_error, ip_address)
            await self._emit(task, "agent.task.failed", {"status": task.status.value, "error": message[:500]})

    async def _load_agent(self, agent_id: uuid.UUID) -> Agent:
        result = await self.db.execute(select(Agent).where(Agent.id == agent_id))
        agent = result.scalar_one_or_none()
        if agent is None:
            raise ValueError(f"Agent {agent_id} not found")
        return agent

    def _build_prompt(self, task: AgentTask) -> str:
        """Build the user prompt from task data."""
        parts = [task.title]
        if task.description:
            parts.append(task.description)
        if task.input_data:
            context = task.input_data.get("context", "")
            if context:
                parts.append(f"Context: {context}")
            instructions = task.input_data.get("instructions", "")
            if instructions:
                parts.append(f"Instructions: {instructions}")
        return "\n\n".join(parts)

    async def _audit_failure(
        self,
        task: AgentTask,
        error: str,
        ip_address: str | None,
    ) -> None:
        await record_audit(
            self.db,
            org_id=task.org_id,
            action=AuditAction.TASK_FAILED,
            actor_id=task.created_by,
            actor_type="system",
            resource_type="agent_task",
            resource_id=task.id,
            details={"error": error},
            ip_address=ip_address,
        )
