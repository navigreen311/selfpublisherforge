"""Dead letter queue — stores failed tasks/events for inspection and manual retry.

Tasks reach it through :func:`record_task_failure`, which the task base class
(``app.tasks.base.ReliableTask.on_failure``) calls when a task fails for good:
a permanent error (never retried) or a transient one whose retries are
exhausted. Storage is the Redis client from ``app.tasks.reliability`` (an
in-memory stand-in under ``ENVIRONMENT=test``).
"""

from __future__ import annotations

import builtins
import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass, field

import redis

logger = logging.getLogger(__name__)

# Redis key namespace
DLQ_KEY = "spf:dead_letter_queue"
DLQ_DETAIL_PREFIX = "spf:dlq:detail:"
DLQ_RESOLVE_PREFIX = "spf:dlq:resolve:"


@dataclass
class DeadLetter:
    """Represents a single failed task or event stored for later retry."""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    source_type: str = ""  # "task" or "event"
    source_name: str = ""  # task name or event type
    payload: dict = field(default_factory=dict)
    error_message: str = ""
    error_type: str = ""
    retry_count: int = 0
    max_retries: int = 0
    created_at: float = field(default_factory=time.time)
    org_id: str | None = None
    correlation_id: str | None = None
    status: str = "pending"  # pending | retried | discarded
    # Set when a platform admin resolves the entry (Q-04): who, when, and for
    # a replay the id of the new task message.
    resolved_by: str | None = None
    resolved_at: float | None = None
    replay_task_id: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> DeadLetter:
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


class DeadLetterQueue:
    """Manages dead-lettered tasks and events in Redis.

    Storage layout
    --------------
    * ``spf:dead_letter_queue`` — Redis sorted set (score = timestamp) of DL ids
    * ``spf:dlq:detail:<id>`` — JSON hash with full dead-letter metadata
    """

    def __init__(self, redis_client: redis.Redis) -> None:  # type: ignore[type-arg]
        self._redis: redis.Redis = redis_client  # type: ignore[type-arg,assignment]

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------
    def add(self, dead_letter: DeadLetter) -> str:
        """Store a new dead letter.  Returns the dead-letter id."""
        detail_key = f"{DLQ_DETAIL_PREFIX}{dead_letter.id}"
        pipe = self._redis.pipeline()
        pipe.set(detail_key, json.dumps(dead_letter.to_dict()))
        pipe.zadd(DLQ_KEY, {dead_letter.id: dead_letter.created_at})
        pipe.execute()
        logger.info("Dead letter stored | id=%s source=%s", dead_letter.id, dead_letter.source_name)
        return dead_letter.id

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------
    def get(self, dl_id: str) -> DeadLetter | None:
        """Fetch a single dead letter by id."""
        raw = self._redis.get(f"{DLQ_DETAIL_PREFIX}{dl_id}")  # type: ignore[assignment]
        if raw is None:
            return None
        raw_str = raw.decode() if isinstance(raw, bytes) else str(raw)
        return DeadLetter.from_dict(json.loads(raw_str))

    def list(self, offset: int = 0, limit: int = 50, status: str | None = None) -> list[DeadLetter]:
        """List dead letters ordered newest-first."""
        ids = self._redis.zrevrange(DLQ_KEY, offset, offset + limit - 1)  # type: ignore[arg-type]
        results: list[DeadLetter] = []
        for dl_id in ids:  # type: ignore[union-attr]
            dl_id_str = dl_id if isinstance(dl_id, str) else dl_id.decode()
            dl = self.get(dl_id_str)
            if dl is None:
                continue
            if status is not None and dl.status != status:
                continue
            results.append(dl)
        return results

    def page(
        self, offset: int = 0, limit: int = 50, status: str | None = None
    ) -> tuple[builtins.list[DeadLetter], int]:
        """One page of dead letters, newest first, and the total that match.

        Unlike :meth:`list`, the status filter is applied *before* paging, so
        a page is always full while matching entries remain.
        """
        if status is None:
            return self.list(offset=offset, limit=limit), self.count()
        ids = self._redis.zrevrange(DLQ_KEY, 0, -1)  # type: ignore[arg-type]
        matching: builtins.list[DeadLetter] = []
        for dl_id in ids:  # type: ignore[union-attr]
            dl = self.get(dl_id if isinstance(dl_id, str) else dl_id.decode())
            if dl is not None and dl.status == status:
                matching.append(dl)
        return matching[offset : offset + limit], len(matching)

    def count(self) -> int:
        """Return total number of dead letters."""
        result = self._redis.zcard(DLQ_KEY)  # type: ignore[assignment]
        return int(result) if result else 0  # type: ignore[arg-type]

    # ------------------------------------------------------------------
    # Retry / discard
    # ------------------------------------------------------------------
    def mark_retried(self, dl_id: str) -> bool:
        """Mark a dead letter as retried.  Returns ``True`` on success."""
        return self._update_status(dl_id, "retried")

    def mark_discarded(self, dl_id: str) -> bool:
        """Mark a dead letter as discarded.  Returns ``True`` on success."""
        return self._update_status(dl_id, "discarded")

    def claim_resolution(self, dl_id: str, ttl_seconds: int = 300) -> bool:
        """Take the exclusive right to resolve (replay or discard) one entry.

        ``SET NX``: of two admins pressing "replay" at once, one wins and the
        other is refused, so a task is never re-enqueued twice from one entry.
        """
        return bool(self._redis.set(f"{DLQ_RESOLVE_PREFIX}{dl_id}", b"1", nx=True, ex=ttl_seconds))

    def release_resolution(self, dl_id: str) -> None:
        """Give the claim back (the resolution failed and may be tried again)."""
        self._redis.delete(f"{DLQ_RESOLVE_PREFIX}{dl_id}")

    def resolve(
        self,
        dl_id: str,
        *,
        status: str,
        resolved_by: str | None,
        replay_task_id: str | None = None,
    ) -> DeadLetter | None:
        """Record how an entry was resolved (``retried`` or ``discarded``)."""
        dl = self.get(dl_id)
        if dl is None:
            return None
        dl.status = status
        dl.resolved_by = resolved_by
        dl.resolved_at = time.time()
        dl.replay_task_id = replay_task_id
        self._redis.set(f"{DLQ_DETAIL_PREFIX}{dl_id}", json.dumps(dl.to_dict()))
        return dl

    def remove(self, dl_id: str) -> bool:
        """Permanently remove a dead letter from the queue."""
        pipe = self._redis.pipeline()
        pipe.delete(f"{DLQ_DETAIL_PREFIX}{dl_id}")
        pipe.zrem(DLQ_KEY, dl_id)
        results = pipe.execute()
        return bool(results[0])

    def purge(self) -> int:
        """Remove all dead letters.  Returns the number purged."""
        count = self.count()
        ids = self._redis.zrange(DLQ_KEY, 0, -1)  # type: ignore[arg-type]
        if ids:
            pipe = self._redis.pipeline()
            for dl_id in ids:  # type: ignore[union-attr]
                dl_id_str = dl_id if isinstance(dl_id, str) else dl_id.decode()
                pipe.delete(f"{DLQ_DETAIL_PREFIX}{dl_id_str}")
            pipe.delete(DLQ_KEY)
            pipe.execute()
        return count

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------
    def _update_status(self, dl_id: str, new_status: str) -> bool:
        dl = self.get(dl_id)
        if dl is None:
            return False
        dl.status = new_status
        self._redis.set(f"{DLQ_DETAIL_PREFIX}{dl_id}", json.dumps(dl.to_dict()))
        return True


# ---------------------------------------------------------------------------
# Routing failed tasks here (P-23)
# ---------------------------------------------------------------------------

_MAX_ERROR_CHARS = 2000


def get_dead_letter_queue() -> DeadLetterQueue:
    """The dead-letter queue on the task layer's Redis client."""
    from app.tasks.reliability import get_task_redis

    return DeadLetterQueue(get_task_redis())


def _json_safe(value: object) -> object:
    """Round-trip through JSON so the stored payload is always serialisable."""
    return json.loads(json.dumps(value, default=str))


def record_task_failure(
    *,
    task_name: str,
    task_id: str | None,
    args: tuple | list | None,
    kwargs: dict | None,
    exc: BaseException,
    retries: int,
    max_retries: int | None,
    org_id: str | None = None,
    correlation_id: str | None = None,
    permanent: bool,
    queue: DeadLetterQueue | None = None,
) -> str | None:
    """Store a task that failed for good. Returns the dead-letter id.

    Never raises: a dead-letter store that is down must not hide the task's
    own failure (it is logged instead).
    """
    try:
        dead_letter = DeadLetter(
            source_type="task",
            source_name=task_name,
            payload={
                "task_id": task_id,
                "args": _json_safe(list(args or [])),
                "kwargs": _json_safe(dict(kwargs or {})),
                "reason": "permanent_error" if permanent else "retries_exhausted",
            },
            error_message=str(exc)[:_MAX_ERROR_CHARS],
            error_type=type(exc).__name__,
            retry_count=int(retries or 0),
            max_retries=int(max_retries or 0),
            org_id=str(org_id) if org_id else None,
            correlation_id=correlation_id,
        )
        dl_id = (queue or get_dead_letter_queue()).add(dead_letter)
        logger.error(
            "Task dead-lettered | task=%s id=%s reason=%s error=%s dl_id=%s",
            task_name,
            task_id,
            dead_letter.payload["reason"],
            dead_letter.error_type,
            dl_id,
        )
        return dl_id
    except Exception:  # - see docstring
        logger.exception("Could not dead-letter failed task %s[%s]", task_name, task_id)
        return None
