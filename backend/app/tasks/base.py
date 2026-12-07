"""Base task classes: tracking, tenant scope, retries, dead-lettering, idempotency.

Class tree::

    celery.Task
      TrackedTask      start/end/error logging, correlation id, duration
        ReliableTask   the app's default task class (``Celery(task_cls=...)``):
                       transient-only retries with jittered backoff, bounded
                       max_retries, dead-letter routing, idempotent redelivery
          OrgScopedTask  acts for ONE organization: ``org_id`` is required and
                         the body runs inside ``tenant_context(org_id)``
            AITask       + token/cost accounting
          SweepTask      crosses organizations (beat sweeps, fan-outs): the
                         body runs inside ``tenant_bypass(reason)`` with the
                         task's declared ``sweep_reason``; called with an
                         ``org_id`` it narrows to that org instead

A task that declares neither ``OrgScopedTask`` nor ``SweepTask`` runs with no
tenant scope at all, so a tenant-table query in it fails closed
(``TenantContextMissingError``). There is no blanket worker bypass.

Retries (``ReliableTask``)
--------------------------
* An exception escaping the body is retried only if it is transient
  (``reliability.is_transient``: network, broker, Redis, DB connection) and
  ``request.retries < max_retries``. Everything else fails at once.
* ``self.retry(exc=...)`` called from a task body obeys the same rule: a
  permanent ``exc`` is raised instead of being retried. That turns the many
  ``except Exception: raise self.retry(exc=exc)`` blocks in the task modules
  into "retry transient errors only" without editing each one.
* Countdown: ``backoff_countdown`` (exponential, equal jitter, capped) unless
  the caller passes ``countdown``/``eta``. ``max_retries`` is never unbounded.

Dead letters
------------
``on_failure`` (a permanent error, or retries exhausted) records the task in
the dead-letter queue (``dead_letter.record_task_failure``).

Idempotency
-----------
With ``task_acks_late`` a message can be delivered twice. Before the body
runs, the delivery claims ``task name + idempotency key`` (the
``idempotency_key`` message header when the sender set one, else the task id)
with ``SET NX EX`` (``reliability.TaskStateStore``). Finished keys are
``done`` for a week, so a redelivery returns a ``duplicate_delivery`` marker
without running the body again. A failed attempt drops its claim so the retry
can run. Plain function calls (``task(...)``, no message) are not deduplicated.
"""

from __future__ import annotations

import contextlib
import importlib
import inspect
import logging
import time
import uuid
from collections.abc import Iterator
from typing import Any, ClassVar, cast

from celery import Task
from celery.exceptions import Ignore, Reject, Retry

from app.tasks.config import get_retry_policy
from app.tasks.reliability import (
    DONE_TTL_SECONDS,
    Claim,
    ClaimState,
    MissingOrgIdError,
    PermanentTaskError,
    TaskInProgressError,
    TaskStateStore,
    backoff_countdown,
    is_transient,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_RETRIES = 3
MAX_RETRIES_CEILING = 10
DEFAULT_LEASE_SECONDS = 3600


class TrackedTask(Task):
    """Base task that logs start/end/error, tracks duration, and injects a correlation ID.

    Every task invocation receives a ``correlation_id`` in its headers.  If the
    caller does not supply one, the task generates its own.  Subclasses may
    override ``on_tracked_start`` / ``on_tracked_success`` / ``on_tracked_failure``
    hooks for custom behaviour without losing the tracking logic.
    """

    abstract = True
    _start_time: float | None = None

    # ------------------------------------------------------------------
    # Celery lifecycle hooks
    # ------------------------------------------------------------------
    def before_start(self, task_id: str, args: tuple, kwargs: dict) -> None:
        self._start_time = time.monotonic()
        self._correlation_id = (
            self.request.get("correlation_id")
            or (self.request.headers or {}).get("correlation_id")
            or str(uuid.uuid4())
        )
        logger.info(
            "Task STARTED  | task=%s id=%s correlation_id=%s",
            self.name,
            task_id,
            self._correlation_id,
        )
        self.on_tracked_start(task_id, args, kwargs)

    def on_success(self, retval: Any, task_id: str, args: tuple, kwargs: dict) -> None:
        duration = self._elapsed()
        logger.info(
            "Task SUCCESS  | task=%s id=%s correlation_id=%s duration=%.3fs",
            self.name,
            task_id,
            getattr(self, "_correlation_id", "N/A"),
            duration,
        )
        self.on_tracked_success(retval, task_id, args, kwargs, duration)

    def on_failure(self, exc: Exception, task_id: str, args: tuple, kwargs: dict, einfo: Any) -> None:
        duration = self._elapsed()
        logger.error(
            "Task FAILED   | task=%s id=%s correlation_id=%s duration=%.3fs error=%s",
            self.name,
            task_id,
            getattr(self, "_correlation_id", "N/A"),
            duration,
            str(exc),
        )
        self.on_tracked_failure(exc, task_id, args, kwargs, einfo, duration)

    # ------------------------------------------------------------------
    # Extension hooks (override in subclasses)
    # ------------------------------------------------------------------
    def on_tracked_start(self, task_id: str, args: tuple, kwargs: dict) -> None:
        """Called after tracking data is initialised."""

    def on_tracked_success(self, retval: Any, task_id: str, args: tuple, kwargs: dict, duration: float) -> None:
        """Called after a successful task completion."""

    def on_tracked_failure(
        self, exc: Exception, task_id: str, args: tuple, kwargs: dict, einfo: Any, duration: float
    ) -> None:
        """Called after a task failure."""

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @property
    def correlation_id(self) -> str:
        return getattr(self, "_correlation_id", "N/A")

    def _elapsed(self) -> float:
        if self._start_time is None:
            return 0.0
        return time.monotonic() - self._start_time

    def apply_retry_policy(self, exc: Exception, **extra_kwargs: Any) -> None:
        """Retry the current task using the retry policy from ``tasks.config``."""
        policy = get_retry_policy(self.name or "")
        self.retry(
            exc=exc,
            max_retries=policy["max_retries"],
            countdown=self._backoff_countdown(policy),
            **extra_kwargs,
        )

    def _backoff_countdown(self, policy: dict) -> int:
        """Calculate exponential backoff countdown based on current retry number."""
        retries = self.request.retries or 0
        base = 60  # 1-minute base
        return cast("int", min(base * (2**retries), policy.get("retry_backoff_max", 300)))


class ReliableTask(TrackedTask):
    """Default task class: transient-only retries, DLQ, idempotent redelivery."""

    abstract = True

    #: Deduplicate redelivered messages (see the module docstring).
    idempotent: ClassVar[bool] = True
    #: Bounded by default; a task may lower it (0 = never retry).
    max_retries: int | None = DEFAULT_MAX_RETRIES
    #: Base and cap (seconds) of the jittered exponential backoff.
    retry_backoff_base: ClassVar[float] = 30.0
    retry_backoff_cap: ClassVar[float] = 3600.0
    #: Extra exception types this task treats as transient, beyond
    #: ``reliability.TRANSIENT_ERRORS`` (classes, or dotted import paths
    #: resolved on first use, e.g. a storage client's "bucket unreachable").
    transient_errors: ClassVar[tuple[Any, ...]] = ()

    _state_store: ClassVar[TaskStateStore] = TaskStateStore()

    # ------------------------------------------------------------------
    # Tenant scope (overridden by OrgScopedTask / SweepTask)
    # ------------------------------------------------------------------
    def tenant_scope(self, args: tuple, kwargs: dict) -> contextlib.AbstractContextManager[Any]:
        """The tenant context the body runs in. Default: none (fail closed)."""
        return contextlib.nullcontext()

    def org_id_for(self, args: tuple, kwargs: dict) -> str | None:
        """The ``org_id`` argument of this call, if the task has one."""
        value = _bound_argument(self, "org_id", args, kwargs)
        return str(value) if value not in (None, "") else None

    # ------------------------------------------------------------------
    # Retry policy
    # ------------------------------------------------------------------
    def _extra_transient_types(self) -> tuple[type[BaseException], ...]:
        resolved: list[type[BaseException]] = []
        for entry in self.transient_errors or ():
            if isinstance(entry, str):
                module_name, _, attr = entry.rpartition(".")
                entry = getattr(importlib.import_module(module_name), attr)
            resolved.append(entry)
        return tuple(resolved)

    def is_transient(self, exc: BaseException | None) -> bool:
        """``reliability.is_transient`` plus this task's ``transient_errors``."""
        if is_transient(exc):
            return True
        extra = self._extra_transient_types()
        return bool(extra) and isinstance(exc, extra) and not isinstance(exc, PermanentTaskError)

    def _effective_max_retries(self) -> int:
        configured = self.max_retries
        if configured is None:
            return DEFAULT_MAX_RETRIES
        return max(0, min(int(configured), MAX_RETRIES_CEILING))

    def retry_countdown(self, retries: int) -> float:
        base = float(self.default_retry_delay or self.retry_backoff_base)
        return backoff_countdown(retries, base=base, cap=max(base, self.retry_backoff_cap))

    def retry(  # type: ignore[override]
        self,
        args: Any = None,
        kwargs: Any = None,
        exc: BaseException | None = None,
        throw: bool = True,
        eta: Any = None,
        countdown: float | None = None,
        max_retries: int | None = None,
        **options: Any,
    ) -> Any:
        """``Task.retry`` that refuses to retry permanent errors.

        A permanent ``exc`` is raised as-is (and dead-lettered by
        ``on_failure``); a transient one is retried with jittered backoff,
        up to a bounded ``max_retries``.
        """
        if exc is not None and not self.is_transient(exc):
            logger.warning("Task %s: permanent error, not retried: %s", self.name, type(exc).__name__)
            raise exc
        if max_retries is None:
            max_retries = self._effective_max_retries()
        else:
            max_retries = max(0, min(int(max_retries), MAX_RETRIES_CEILING))
        if countdown is None and eta is None:
            countdown = self.retry_countdown(self.request.retries or 0)
        return super().retry(
            args=args,
            kwargs=kwargs,
            exc=exc,
            throw=throw,
            eta=eta,
            countdown=countdown,
            max_retries=max_retries,
            **options,
        )

    # ------------------------------------------------------------------
    # Idempotency
    # ------------------------------------------------------------------
    def idempotency_key(self) -> str | None:
        request = self.request
        header_key = getattr(request, "idempotency_key", None)
        if not header_key:
            header_key = (getattr(request, "headers", None) or {}).get("idempotency_key")
        return str(header_key or request.id or "") or None

    def _lease_seconds(self) -> int:
        limit = self.time_limit or self.soft_time_limit or DEFAULT_LEASE_SECONDS
        return int(limit) + 60

    # ------------------------------------------------------------------
    # Invocation
    # ------------------------------------------------------------------
    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        request = self.request
        if request.called_directly:
            # A plain function call: no message, nothing to retry or dedupe.
            with self.tenant_scope(args, kwargs):
                return super().__call__(*args, **kwargs)

        scope = self.tenant_scope(args, kwargs)  # may refuse (MissingOrgIdError)

        claim: Claim | None = None
        key = self.idempotency_key() if self.idempotent else None
        if key:
            claim = self._state_store.claim(self.name, key, self._lease_seconds())
            if claim.state is ClaimState.DONE:
                logger.info("Task %s: duplicate delivery of %s skipped (already done)", self.name, key)
                return {"status": "duplicate_delivery", "task": self.name, "idempotency_key": key}
            if claim.state is ClaimState.RUNNING:
                # Another delivery holds the claim (or died holding it): come
                # back after a backoff; the lease expires if its worker died.
                raise self.retry(exc=TaskInProgressError(f"{self.name}[{key}] is already running"))

        try:
            with scope:
                result = self._run_body(args, kwargs)
        except (Retry, Ignore, Reject):
            if claim is not None:
                self._state_store.release(claim)
            raise
        except BaseException as exc:
            if claim is not None:
                self._state_store.release(claim)
            if self.is_transient(exc) and (request.retries or 0) < self._effective_max_retries():
                raise self.retry(exc=exc) from exc
            raise
        if claim is not None:
            self._state_store.complete(claim, DONE_TTL_SECONDS)
        return result

    def _run_body(self, args: tuple, kwargs: dict) -> Any:
        """Run ``self.run`` without pushing a second request context.

        Celery's own ``Task.__call__`` pushes a fresh (empty) request; the
        tracer has already pushed the real one (id, retries, headers), and the
        body's ``self.retry`` needs it. Mirrors the worker's stack protection.
        """
        return self.run(*args, **kwargs)

    # ------------------------------------------------------------------
    # Failure routing
    # ------------------------------------------------------------------
    def on_failure(self, exc: Exception, task_id: str, args: tuple, kwargs: dict, einfo: Any) -> None:
        super().on_failure(exc, task_id, args, kwargs, einfo)
        from app.tasks.dead_letter import record_task_failure

        retries = int(self.request.retries or 0)
        record_task_failure(
            task_name=self.name,
            task_id=task_id,
            args=args,
            kwargs=kwargs,
            exc=exc,
            retries=retries,
            max_retries=self._effective_max_retries(),
            org_id=_safe_org(self, args, kwargs),
            correlation_id=getattr(self, "_correlation_id", None),
            permanent=not self.is_transient(exc),
        )


def _bound_argument(task: Task, name: str, args: tuple, kwargs: dict) -> Any:
    """The value the task's ``run`` would receive for parameter ``name``.

    ``name`` may be dotted (``notification.org_id``): the first part names the
    parameter, the rest are keys into a dict argument.
    """
    head, _, rest = name.partition(".")
    value: Any
    if head in kwargs:
        value = kwargs[head]
    else:
        try:
            bound = inspect.signature(task.run).bind_partial(*args, **kwargs)
        except (TypeError, ValueError):
            return None
        value = bound.arguments.get(head)
    for part in rest.split(".") if rest else ():
        value = value.get(part) if isinstance(value, dict) else None
    return value


def _safe_org(task: Task, args: tuple, kwargs: dict) -> str | None:
    try:
        value = task.org_id_for(args, kwargs)  # type: ignore[attr-defined]
    except Exception:  # - dead-letter metadata only
        return None
    return str(value) if value else None


def _coerce_org_id(value: Any) -> uuid.UUID | None:
    if value is None or value == "":
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


class OrgScopedTask(ReliableTask):
    """A task that acts for exactly one organization.

    ``org_id`` is a required argument (positional or keyword; ``org_id_arg``
    names another parameter, dotted for a dict argument). A call without a
    valid one is refused with :class:`MissingOrgIdError` -- permanent, so it
    is dead-lettered rather than retried. The body runs inside
    ``tenant_context(org_id)``: every query on a tenant table is filtered to
    that org, so a forged ``(org_id, id)`` pair finds nothing.
    """

    abstract = True
    org_id_arg: ClassVar[str] = "org_id"

    def org_id_for(self, args: tuple, kwargs: dict) -> str | None:
        value = _bound_argument(self, self.org_id_arg, args, kwargs)
        return str(value) if value not in (None, "") else None

    def require_org(self, args: tuple, kwargs: dict) -> uuid.UUID:
        raw = _bound_argument(self, self.org_id_arg, args, kwargs)
        org = _coerce_org_id(raw)
        if org is None:
            raise MissingOrgIdError(
                f"Task {self.name} requires a valid {self.org_id_arg!r} argument (got {raw!r}); refused."
            )
        return org

    def tenant_scope(self, args: tuple, kwargs: dict) -> contextlib.AbstractContextManager[Any]:
        from app.core.tenant import tenant_context

        return tenant_context(self.require_org(args, kwargs))

    def before_start(self, task_id: str, args: tuple, kwargs: dict) -> None:
        super().before_start(task_id, args, kwargs)
        self._org_id = self.org_id_for(args, kwargs)

    @property
    def org_id(self) -> str | None:
        return getattr(self, "_org_id", None)


class SweepTask(ReliableTask):
    """A task that crosses organizations: beat sweeps and per-org fan-outs.

    The body runs inside ``tenant_bypass(<task name>: <sweep_reason>)``; the
    reason is mandatory (declare ``sweep_reason=...`` on the task). Called with
    a valid ``org_id`` argument, the task narrows to that org with
    ``tenant_context`` instead of bypassing.
    """

    abstract = True
    sweep_reason: ClassVar[str] = ""

    def tenant_scope(self, args: tuple, kwargs: dict) -> contextlib.AbstractContextManager[Any]:
        from app.core.tenant import tenant_bypass, tenant_context

        org = _coerce_org_id(_bound_argument(self, "org_id", args, kwargs))
        if org is not None:
            return tenant_context(org)
        reason = (self.sweep_reason or "").strip()
        if not reason:
            raise MissingOrgIdError(f"SweepTask {self.name} declares no sweep_reason; refusing to bypass the guard.")
        return tenant_bypass(f"celery sweep {self.name}: {reason}")


class AITask(OrgScopedTask):
    """Task specialised for AI / LLM workloads.

    Provides token tracking, cost calculation, and budget-checking helpers.
    """

    abstract = True

    # Cost per 1 000 tokens (USD) — override per model as needed
    COST_PER_1K_INPUT_TOKENS: float = 0.003
    COST_PER_1K_OUTPUT_TOKENS: float = 0.015

    def before_start(self, task_id: str, args: tuple, kwargs: dict) -> None:
        super().before_start(task_id, args, kwargs)
        self._input_tokens: int = 0
        self._output_tokens: int = 0

    # ------------------------------------------------------------------
    # Token tracking helpers
    # ------------------------------------------------------------------
    def record_tokens(self, input_tokens: int, output_tokens: int) -> None:
        """Accumulate token usage for the current invocation."""
        self._input_tokens += input_tokens
        self._output_tokens += output_tokens

    @property
    def total_input_tokens(self) -> int:
        return getattr(self, "_input_tokens", 0)

    @property
    def total_output_tokens(self) -> int:
        return getattr(self, "_output_tokens", 0)

    def calculate_cost(self) -> float:
        """Return estimated cost in USD for the tokens consumed so far."""
        input_cost = (self.total_input_tokens / 1000) * self.COST_PER_1K_INPUT_TOKENS
        output_cost = (self.total_output_tokens / 1000) * self.COST_PER_1K_OUTPUT_TOKENS
        return round(input_cost + output_cost, 6)

    def check_budget(self, budget_usd: float) -> bool:
        """Return ``True`` if current cost is within the given budget."""
        return self.calculate_cost() <= budget_usd

    def on_tracked_success(self, retval: Any, task_id: str, args: tuple, kwargs: dict, duration: float) -> None:
        logger.info(
            "AITask TOKENS | task=%s id=%s input=%d output=%d cost=$%.6f",
            self.name,
            task_id,
            self.total_input_tokens,
            self.total_output_tokens,
            self.calculate_cost(),
        )


def is_scoped(task: Task) -> bool:
    """True if ``task`` declares its tenant scope (org-scoped or sweep)."""
    return isinstance(task, OrgScopedTask | SweepTask)


def iter_scope_errors(tasks: dict[str, Task]) -> Iterator[str]:
    """Names of app tasks that declare no tenant scope (for the registry test)."""
    for name, task in tasks.items():
        if name.startswith("celery."):
            continue
        if not is_scoped(task):
            yield name
