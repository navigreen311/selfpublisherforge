"""Reading and resolving the task dead-letter queue (Q-04).

``app.tasks.dead_letter`` stores every task that failed for good (a permanent
error, or a transient one whose retries ran out). This module is its reader
for the platform-admin panel: list, inspect, replay, discard.

* **Platform admins only.** Entries span organizations, so the routes live on
  the admin router (``require_platform_admin``); an org owner or admin gets 403.
* **No secrets out.** A stored payload is the task's original arguments and
  can hold personal data or credentials. What the API returns is redacted:
  values under keys that look like credentials (password, token, secret, api
  key, authorization, cookie, ...) are replaced, and ``key=value`` /
  ``Bearer`` credentials inside strings (error messages included) are masked.
  Replay uses the stored, unredacted arguments: the task needs them.
* **Replay = the original task, a new idempotency key.** The original message's
  key is already claimed ("done" or released) in the P-23 idempotency store;
  a new key makes the worker run the body again instead of answering
  ``duplicate_delivery``. One entry is replayed at most once (a Redis claim
  plus the ``pending`` status check).
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from app.core.exceptions import AppException
from app.modules.admin.schemas import DeadLetterItem, DeadLetterListResponse
from app.tasks.dead_letter import DeadLetter, DeadLetterQueue, get_dead_letter_queue

logger = logging.getLogger(__name__)

REDACTED = "[REDACTED]"
STATUSES = ("pending", "retried", "discarded")

# A key is sensitive when one of these appears in it (case-insensitive), so
# ``password``, ``new_password``, ``access_token``, ``X-Api-Key`` all match.
_SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "api-key",
    "authorization",
    "cookie",
    "credential",
    "private_key",
    "signature",
)
# ``password=hunter2`` / ``token: abc`` inside free text, and bearer tokens.
# Plain alternations with one bounded ``\S+``: no nested quantifiers.
_INLINE_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[_-]?key|authorization)(\s*[:=]\s*)[^\s,;&]+",
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_MAX_DEPTH = 20


def _is_sensitive_key(key: Any) -> bool:
    lowered = str(key).lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def redact_text(text: str) -> str:
    """Mask ``key=value`` credentials and bearer tokens inside a string."""
    text = _BEARER_RE.sub(f"Bearer {REDACTED}", text)
    return _INLINE_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)


def redact(value: Any, _depth: int = 0) -> Any:
    """A copy of ``value`` with credential-looking keys and inline secrets masked."""
    if _depth > _MAX_DEPTH:
        return REDACTED
    if isinstance(value, dict):
        return {
            k: (REDACTED if _is_sensitive_key(k) and v not in (None, "") else redact(v, _depth + 1))
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact(v, _depth + 1) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def _ts(value: float | None) -> datetime | None:
    return datetime.fromtimestamp(value, UTC) if value else None


def to_item(dl: DeadLetter) -> DeadLetterItem:
    return DeadLetterItem(
        id=dl.id,
        source_type=dl.source_type,
        source_name=dl.source_name,
        payload=redact(dl.payload),
        error_message=redact_text(dl.error_message or ""),
        error_type=dl.error_type,
        retry_count=dl.retry_count,
        max_retries=dl.max_retries,
        created_at=_ts(dl.created_at) or datetime.now(UTC),
        org_id=dl.org_id,
        correlation_id=dl.correlation_id,
        status=dl.status,
        resolved_by=dl.resolved_by,
        resolved_at=_ts(dl.resolved_at),
        replay_task_id=dl.replay_task_id,
    )


def _queue(queue: DeadLetterQueue | None) -> DeadLetterQueue:
    return queue or get_dead_letter_queue()


def list_dead_letters(
    *, offset: int = 0, limit: int = 50, status: str | None = None, queue: DeadLetterQueue | None = None
) -> DeadLetterListResponse:
    if status is not None and status not in STATUSES:
        raise AppException(status_code=422, code="INVALID_STATUS", message=f"status must be one of {STATUSES}")
    items, total = _queue(queue).page(offset=offset, limit=limit, status=status)
    return DeadLetterListResponse(
        items=[to_item(dl) for dl in items], total=total, limit=limit, offset=offset, status=status
    )


def _get_or_404(queue: DeadLetterQueue, dl_id: str) -> DeadLetter:
    dl = queue.get(dl_id)
    if dl is None:
        raise AppException(status_code=404, code="DEAD_LETTER_NOT_FOUND", message="Dead letter not found")
    return dl


def get_dead_letter(dl_id: str, *, queue: DeadLetterQueue | None = None) -> DeadLetterItem:
    return to_item(_get_or_404(_queue(queue), dl_id))


def _not_pending(dl: DeadLetter) -> AppException:
    return AppException(
        status_code=409,
        code="DEAD_LETTER_RESOLVED",
        message=f"This dead letter is already {dl.status}.",
    )


def default_enqueue(task_name: str, args: list[Any], kwargs: dict[str, Any], idempotency_key: str) -> str:
    """Send the task by name with a fresh idempotency key. Returns the new task id."""
    from app.tasks import celery_app

    result = celery_app.send_task(task_name, args=args, kwargs=kwargs, headers={"idempotency_key": idempotency_key})
    return str(result.id)


def replay_dead_letter(
    dl_id: str,
    *,
    actor_id: str,
    queue: DeadLetterQueue | None = None,
    enqueue: Callable[[str, list[Any], dict[str, Any], str], str] | None = None,
) -> tuple[DeadLetter, str]:
    """Re-enqueue the dead-lettered task with its original arguments.

    Returns the updated entry and the new idempotency key. Raises 404 (no such
    entry), 409 (not a task, already resolved, or being resolved right now),
    503 (the broker refused the message; the entry stays pending).
    """
    q = _queue(queue)
    dl = _get_or_404(q, dl_id)
    if dl.source_type != "task":
        raise AppException(
            status_code=409, code="DEAD_LETTER_NOT_REPLAYABLE", message="Only failed tasks can be replayed."
        )
    if dl.status != "pending":
        raise _not_pending(dl)
    if not q.claim_resolution(dl_id):
        raise AppException(
            status_code=409, code="DEAD_LETTER_BUSY", message="This dead letter is being resolved by someone else."
        )
    try:
        dl = _get_or_404(q, dl_id)  # re-read under the claim
        if dl.status != "pending":
            raise _not_pending(dl)
        payload = dl.payload or {}
        args = list(payload.get("args") or [])
        kwargs = dict(payload.get("kwargs") or {})
        key = f"dlq-replay:{dl.id}:{uuid.uuid4().hex}"
        try:
            task_id = (enqueue or default_enqueue)(dl.source_name, args, kwargs, key)
        except Exception as exc:
            logger.warning("DLQ replay of %s (%s) could not be enqueued", dl_id, dl.source_name, exc_info=True)
            raise AppException(
                status_code=503,
                code="TASK_QUEUE_UNAVAILABLE",
                message="The task queue is unavailable; the dead letter is unchanged.",
            ) from exc
        resolved = q.resolve(dl_id, status="retried", resolved_by=actor_id, replay_task_id=task_id)
    except BaseException:
        q.release_resolution(dl_id)
        raise
    assert resolved is not None
    return resolved, key


def discard_dead_letter(dl_id: str, *, actor_id: str, queue: DeadLetterQueue | None = None) -> DeadLetter:
    """Mark the entry discarded (kept for the record; never replayed)."""
    q = _queue(queue)
    dl = _get_or_404(q, dl_id)
    if dl.status != "pending":
        raise _not_pending(dl)
    if not q.claim_resolution(dl_id):
        raise AppException(
            status_code=409, code="DEAD_LETTER_BUSY", message="This dead letter is being resolved by someone else."
        )
    try:
        dl = _get_or_404(q, dl_id)
        if dl.status != "pending":
            raise _not_pending(dl)
        resolved = q.resolve(dl_id, status="discarded", resolved_by=actor_id)
    except BaseException:
        q.release_resolution(dl_id)
        raise
    assert resolved is not None
    return resolved


def audit_org_id(dl: DeadLetter) -> uuid.UUID | None:
    """The entry's org as a UUID for the audit row (None if absent or malformed)."""
    try:
        return uuid.UUID(str(dl.org_id)) if dl.org_id else None
    except ValueError:
        return None


__all__ = [
    "REDACTED",
    "audit_org_id",
    "default_enqueue",
    "discard_dead_letter",
    "get_dead_letter",
    "list_dead_letters",
    "redact",
    "redact_text",
    "replay_dead_letter",
    "to_item",
]
