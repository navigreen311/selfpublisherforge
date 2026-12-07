"""Task reliability primitives (P-23): error classes, backoff, idempotency.

* **Transient vs permanent errors.** Only a transient error (the network, the
  broker, Redis, or the database connection failing) is worth retrying: the
  same call can succeed a minute later. Everything else -- a bad argument, a
  missing row, a bug -- fails the same way every time, so retrying it only
  delays the dead-letter entry and repeats side effects. :func:`is_transient`
  makes that call for the task base classes in ``app.tasks.base``.
* **Backoff with jitter.** :func:`backoff_countdown` grows exponentially with
  the retry number and spreads retries out ("equal jitter") so a burst of
  failures does not come back as a burst of retries.
* **Idempotency with ``acks_late``.** The broker may deliver the same message
  twice (worker lost after the work but before the ack, visibility timeout).
  :class:`TaskStateStore` claims ``task name + idempotency key`` with Redis
  ``SET NX EX`` before the task body runs, records ``done`` when it finishes
  and drops the claim when it fails (so a retry can run). A redelivered
  message whose key is ``done`` is skipped; one whose key is still ``running``
  (another worker has it, or a worker died holding it) is retried later, after
  the claim lease expires.

Storage: Redis at ``settings.REDIS_URL``. With ``ENVIRONMENT=test`` an
in-process :class:`InMemoryRedis` stands in (fakeredis is not a dependency);
it implements exactly the commands this module and the dead-letter queue use.
Outside tests nothing falls back to memory: if Redis is unreachable the claim
raises a Redis connection error, which is transient, so the task is retried.
"""

from __future__ import annotations

import fnmatch
import random
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any

# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------


class PermanentTaskError(Exception):
    """A failure that will not go away on retry (never retried)."""


class TransientTaskError(Exception):
    """A failure worth retrying (raise it to ask for a retry explicitly)."""


class MissingOrgIdError(PermanentTaskError):
    """An org-scoped task was sent without a valid ``org_id``."""


class TaskInProgressError(TransientTaskError):
    """Another delivery of the same message holds the idempotency claim."""


def _transient_types() -> tuple[type[BaseException], ...]:
    types: list[type[BaseException]] = [TransientTaskError, ConnectionError, TimeoutError]
    try:
        from sqlalchemy import exc as sa_exc

        # OperationalError: lost connection, server gone, lock timeout,
        # serialization failure. TimeoutError: connection pool exhausted.
        types += [sa_exc.OperationalError, sa_exc.DisconnectionError, sa_exc.TimeoutError]
    except ImportError:  # pragma: no cover - sqlalchemy is a hard dependency
        pass
    try:
        import httpx

        types += [httpx.TransportError]  # connect/read/write/pool timeouts, network errors
    except ImportError:  # pragma: no cover
        pass
    try:
        import redis.exceptions as redis_exc

        types += [redis_exc.ConnectionError, redis_exc.TimeoutError]
    except ImportError:  # pragma: no cover
        pass
    try:
        from kombu.exceptions import OperationalError as KombuOperationalError

        types += [KombuOperationalError]
    except ImportError:  # pragma: no cover
        pass
    return tuple(types)


TRANSIENT_ERRORS: tuple[type[BaseException], ...] = _transient_types()


def is_transient(exc: BaseException | None) -> bool:
    """True if ``exc`` (or an exception it was raised from) is transient.

    A :class:`PermanentTaskError` anywhere in the chain wins: it is never
    transient. The chain is followed through ``__cause__`` / ``__context__``
    because task bodies often wrap the original error.
    """
    seen = 0
    current: BaseException | None = exc
    found = False
    while current is not None and seen < 8:
        if isinstance(current, PermanentTaskError):
            return False
        if isinstance(current, TRANSIENT_ERRORS):
            found = True
        current = current.__cause__ or current.__context__
        seen += 1
    return found


# ---------------------------------------------------------------------------
# Backoff
# ---------------------------------------------------------------------------

DEFAULT_BACKOFF_BASE = 30.0
DEFAULT_BACKOFF_MAX = 3600.0


def backoff_countdown(
    retries: int,
    *,
    base: float = DEFAULT_BACKOFF_BASE,
    cap: float = DEFAULT_BACKOFF_MAX,
    rng: random.Random | None = None,
) -> float:
    """Seconds to wait before retry number ``retries + 1``.

    Exponential (``base * 2**retries``, capped at ``cap``) with equal jitter:
    the result lies in ``[exp/2, exp]``, so it always grows with the retry
    number on average but two tasks failing together do not retry together.
    """
    base = max(1.0, float(base))
    cap = max(base, float(cap))
    exp = min(cap, base * (2 ** max(0, retries)))
    r = rng or random
    return float(exp / 2 + r.uniform(0, exp / 2))


# ---------------------------------------------------------------------------
# A minimal in-memory Redis for tests
# ---------------------------------------------------------------------------


class _Pipeline:
    def __init__(self, client: InMemoryRedis) -> None:
        self._client = client
        self._calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Any:
        def _queue(*args: Any, **kwargs: Any) -> _Pipeline:
            self._calls.append((name, args, kwargs))
            return self

        return _queue

    def execute(self) -> list[Any]:
        with self._client._lock:
            return [getattr(self._client, name)(*a, **kw) for name, a, kw in self._calls]


class InMemoryRedis:
    """The subset of the redis-py client the task layer uses, in memory.

    Strings with ``SET NX EX`` and expiry, plus sorted sets for the
    dead-letter queue. Thread-safe. For ``ENVIRONMENT=test`` only.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._strings: dict[str, tuple[bytes, float | None]] = {}
        self._zsets: dict[str, dict[str, float]] = {}

    @staticmethod
    def _b(value: Any) -> bytes:
        if isinstance(value, bytes):
            return value
        return str(value).encode()

    def _alive(self, key: str) -> bool:
        item = self._strings.get(key)
        if item is None:
            return False
        expires = item[1]
        if expires is not None and expires <= time.monotonic():
            del self._strings[key]
            return False
        return True

    def set(self, name: str, value: Any, ex: int | float | None = None, nx: bool = False) -> bool | None:
        with self._lock:
            if nx and self._alive(name):
                return None
            expires = time.monotonic() + float(ex) if ex else None
            self._strings[name] = (self._b(value), expires)
            return True

    def get(self, name: str) -> bytes | None:
        with self._lock:
            return self._strings[name][0] if self._alive(name) else None

    def delete(self, *names: str) -> int:
        with self._lock:
            removed = 0
            for name in names:
                if self._alive(name):
                    del self._strings[name]
                    removed += 1
                if name in self._zsets:
                    del self._zsets[name]
                    removed += 1
            return removed

    def keys(self, pattern: str = "*") -> list[bytes]:
        with self._lock:
            names = [k for k in list(self._strings) if self._alive(k)] + list(self._zsets)
            return [k.encode() for k in names if fnmatch.fnmatchcase(k, pattern)]

    def zadd(self, name: str, mapping: dict[str, float]) -> int:
        with self._lock:
            zset = self._zsets.setdefault(name, {})
            added = sum(1 for member in mapping if member not in zset)
            zset.update({str(k): float(v) for k, v in mapping.items()})
            return added

    def _ordered(self, name: str, reverse: bool) -> list[str]:
        zset = self._zsets.get(name, {})
        return [m for m, _ in sorted(zset.items(), key=lambda kv: (kv[1], kv[0]), reverse=reverse)]

    @staticmethod
    def _slice(items: list[str], start: int, end: int) -> list[bytes]:
        stop = None if end == -1 else end + 1
        return [m.encode() for m in items[start:stop]]

    def zrange(self, name: str, start: int, end: int) -> list[bytes]:
        with self._lock:
            return self._slice(self._ordered(name, reverse=False), start, end)

    def zrevrange(self, name: str, start: int, end: int) -> list[bytes]:
        with self._lock:
            return self._slice(self._ordered(name, reverse=True), start, end)

    def zcard(self, name: str) -> int:
        with self._lock:
            return len(self._zsets.get(name, {}))

    def zrem(self, name: str, *members: str) -> int:
        with self._lock:
            zset = self._zsets.get(name, {})
            return sum(1 for m in members if zset.pop(str(m), None) is not None)

    def pipeline(self) -> _Pipeline:
        return _Pipeline(self)

    def flushall(self) -> None:
        with self._lock:
            self._strings.clear()
            self._zsets.clear()


# ---------------------------------------------------------------------------
# The Redis client the task layer uses
# ---------------------------------------------------------------------------

_client_lock = threading.Lock()
_client: Any = None


def get_task_redis() -> Any:
    """The Redis client for idempotency claims and the dead-letter queue."""
    global _client
    if _client is not None:
        return _client
    with _client_lock:
        if _client is None:
            from app.config import get_settings

            settings = get_settings()
            if settings.ENVIRONMENT == "test":
                _client = InMemoryRedis()
            else:
                import redis

                _client = redis.Redis.from_url(
                    settings.REDIS_URL,
                    socket_connect_timeout=2,
                    socket_timeout=2,
                )
        return _client


def set_task_redis(client: Any) -> Any:
    """Replace the client (tests, scripts). Returns the previous one."""
    global _client
    with _client_lock:
        previous, _client = _client, client
    return previous


# ---------------------------------------------------------------------------
# Idempotency claims
# ---------------------------------------------------------------------------

IDEMPOTENCY_PREFIX = "spf:task-idem:"
DONE_TTL_SECONDS = 7 * 24 * 3600
_RUNNING = b"running"
_DONE = b"done"


class ClaimState(Enum):
    CLAIMED = "claimed"  # this delivery runs the body
    DONE = "done"  # an earlier delivery finished: skip
    RUNNING = "running"  # another delivery holds the claim: retry later


@dataclass(frozen=True)
class Claim:
    state: ClaimState
    key: str


class TaskStateStore:
    """``SET NX EX`` claims on ``task name + idempotency key``."""

    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    @property
    def client(self) -> Any:
        return self._client if self._client is not None else get_task_redis()

    @staticmethod
    def redis_key(task_name: str, idempotency_key: str) -> str:
        return f"{IDEMPOTENCY_PREFIX}{task_name}:{idempotency_key}"

    def claim(self, task_name: str, idempotency_key: str, lease_seconds: int) -> Claim:
        key = self.redis_key(task_name, idempotency_key)
        if self.client.set(key, _RUNNING, nx=True, ex=max(1, int(lease_seconds))):
            return Claim(ClaimState.CLAIMED, key)
        value = self.client.get(key)
        if value is None:  # expired between the two calls: try once more
            if self.client.set(key, _RUNNING, nx=True, ex=max(1, int(lease_seconds))):
                return Claim(ClaimState.CLAIMED, key)
            value = self.client.get(key)
        raw = value if isinstance(value, bytes) else str(value).encode()
        return Claim(ClaimState.DONE if raw == _DONE else ClaimState.RUNNING, key)

    def complete(self, claim: Claim, ttl_seconds: int = DONE_TTL_SECONDS) -> None:
        self.client.set(claim.key, _DONE, ex=ttl_seconds)

    def release(self, claim: Claim) -> None:
        self.client.delete(claim.key)

    def state(self, task_name: str, idempotency_key: str) -> str | None:
        value = self.client.get(self.redis_key(task_name, idempotency_key))
        if value is None:
            return None
        return value.decode() if isinstance(value, bytes) else str(value)


__all__ = [
    "DONE_TTL_SECONDS",
    "TRANSIENT_ERRORS",
    "Claim",
    "ClaimState",
    "InMemoryRedis",
    "MissingOrgIdError",
    "PermanentTaskError",
    "TaskInProgressError",
    "TaskStateStore",
    "TransientTaskError",
    "backoff_countdown",
    "get_task_redis",
    "is_transient",
    "set_task_redis",
]
