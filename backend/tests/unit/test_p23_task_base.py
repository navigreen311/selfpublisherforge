"""P-23: task base classes -- tenant scope, transient-only retries, DLQ, idempotency.

The probe tasks are registered on the real ``celery_app`` and run through
Celery's eager tracer (``apply``), the same trace a worker uses: request
context, retries (eager ``apply`` re-applies a retried task synchronously),
``on_failure``. Fails on main: ``app.tasks.reliability`` and the
``ReliableTask`` / ``SweepTask`` classes do not exist there, ``OrgScopedTask``
only logs a warning when ``org_id`` is missing, no task is ever dead-lettered
and a redelivered message runs its body again.
"""

from __future__ import annotations

import random
import uuid
from typing import Any

import httpx
import pytest
from celery import Task as CeleryTask
from celery.exceptions import Retry
from sqlalchemy.exc import OperationalError

from app.core.tenant import get_bypass_reason, get_current_org
from app.tasks import celery_app
from app.tasks.base import OrgScopedTask, ReliableTask, SweepTask
from app.tasks.dead_letter import get_dead_letter_queue
from app.tasks.reliability import (
    InMemoryRedis,
    MissingOrgIdError,
    PermanentTaskError,
    TaskStateStore,
    TransientTaskError,
    backoff_countdown,
    is_transient,
    set_task_redis,
)

# ---------------------------------------------------------------------------
# Probe tasks (registered once per process)
# ---------------------------------------------------------------------------

CALLS: dict[str, list[Any]] = {}


def _record(name: str, value: Any = None) -> None:
    CALLS.setdefault(name, []).append(value)


class FlakyError(Exception):
    """A domain error a task declares transient via ``transient_errors``."""


@celery_app.task(name="p23.probe.org", base=OrgScopedTask, bind=True)
def org_probe(self, item_id: str, org_id: str | None = None) -> dict:
    _record("org", (item_id, get_current_org(), get_bypass_reason()))
    return {"org": str(get_current_org())}


@celery_app.task(name="p23.probe.org_dotted", base=OrgScopedTask, org_id_arg="payload.org_id", bind=True)
def org_dotted_probe(self, payload: dict) -> None:
    _record("org_dotted", get_current_org())


@celery_app.task(name="p23.probe.sweep", base=SweepTask, sweep_reason="probe every org", bind=True)
def sweep_probe(self, org_id: str | None = None) -> None:
    _record("sweep", (get_current_org(), get_bypass_reason()))


@celery_app.task(name="p23.probe.sweep_no_reason", base=SweepTask, bind=True)
def sweep_no_reason_probe(self) -> None:
    _record("sweep_no_reason")


@celery_app.task(name="p23.probe.transient", bind=True, max_retries=2)
def transient_probe(self) -> None:
    _record("transient", self.request.retries)
    raise OperationalError("SELECT 1", {}, ConnectionError("server closed the connection"))


@celery_app.task(name="p23.probe.permanent", bind=True, max_retries=3)
def permanent_probe(self) -> None:
    _record("permanent", self.request.retries)
    raise ValueError("bad input")


@celery_app.task(name="p23.probe.blanket_retry", bind=True, max_retries=3)
def blanket_retry_probe(self) -> None:
    """The pattern most task modules use: retry whatever went wrong."""
    _record("blanket", self.request.retries)
    try:
        raise KeyError("missing field")
    except Exception as exc:
        raise self.retry(exc=exc) from exc


@celery_app.task(name="p23.probe.flaky_once", bind=True, max_retries=3)
def flaky_once_probe(self) -> str:
    _record("flaky_once", self.request.retries)
    if self.request.retries == 0:
        raise httpx.ConnectError("connection refused")
    return "ok"


@celery_app.task(name="p23.probe.domain_transient", bind=True, max_retries=1, transient_errors=(FlakyError,))
def domain_transient_probe(self) -> None:
    _record("domain", self.request.retries)
    try:
        raise FlakyError("bucket unreachable")
    except FlakyError as exc:
        raise self.retry(exc=exc) from exc


@celery_app.task(name="p23.probe.unbounded", bind=True, max_retries=None)
def unbounded_probe(self) -> None:
    _record("unbounded", self.request.retries)
    raise ConnectionError("down")


@celery_app.task(name="p23.probe.side_effect", bind=True)
def side_effect_probe(self, value: str) -> str:
    _record("side_effect", value)
    return value


@pytest.fixture(autouse=True)
def _fresh_state():
    CALLS.clear()
    previous = set_task_redis(InMemoryRedis())
    yield
    set_task_redis(previous)


def _dead_letters() -> list:
    return get_dead_letter_queue().list(limit=100)


# ---------------------------------------------------------------------------
# OrgScopedTask
# ---------------------------------------------------------------------------


class TestOrgScopedTask:
    def test_body_runs_inside_tenant_context_of_its_org(self):
        org = uuid.uuid4()
        result = org_probe.apply(args=["item-1"], kwargs={"org_id": str(org)})
        assert result.successful(), result.traceback
        assert CALLS["org"] == [("item-1", org, None)]  # narrowed to the org, no bypass
        assert get_current_org() is None  # reset afterwards

    def test_org_id_is_found_in_its_positional_slot(self):
        org = uuid.uuid4()
        org_probe.apply(args=["item-1", str(org)])
        assert CALLS["org"][0][1] == org

    def test_missing_org_id_is_refused_before_the_body_runs(self):
        result = org_probe.apply(args=["item-1"], throw=False)
        assert result.failed()
        assert isinstance(result.result, MissingOrgIdError)
        assert "org" not in CALLS

    def test_invalid_org_id_is_refused(self):
        result = org_probe.apply(args=["item-1"], kwargs={"org_id": "not-a-uuid"}, throw=False)
        assert isinstance(result.result, MissingOrgIdError)
        assert "org" not in CALLS

    def test_missing_org_is_permanent_and_dead_lettered_not_retried(self):
        org_probe.apply(args=["item-1"], throw=False)
        [dl] = _dead_letters()
        assert dl.source_name == "p23.probe.org"
        assert dl.error_type == "MissingOrgIdError"
        assert dl.payload["reason"] == "permanent_error"
        assert dl.retry_count == 0

    def test_direct_call_is_refused_too(self):
        with pytest.raises(MissingOrgIdError):
            org_probe("item-1")
        org = uuid.uuid4()
        assert org_probe("item-1", org_id=str(org)) == {"org": str(org)}

    def test_dotted_org_argument_reads_a_dict_field(self):
        org = uuid.uuid4()
        org_dotted_probe.apply(kwargs={"payload": {"org_id": str(org)}})
        assert CALLS["org_dotted"] == [org]
        result = org_dotted_probe.apply(kwargs={"payload": {}}, throw=False)
        assert isinstance(result.result, MissingOrgIdError)


# ---------------------------------------------------------------------------
# SweepTask
# ---------------------------------------------------------------------------


class TestSweepTask:
    def test_sweep_runs_inside_a_named_bypass(self):
        sweep_probe.apply()
        assert CALLS["sweep"] == [(None, "celery sweep p23.probe.sweep: probe every org")]
        assert get_bypass_reason() is None

    def test_sweep_given_an_org_narrows_instead_of_bypassing(self):
        org = uuid.uuid4()
        sweep_probe.apply(kwargs={"org_id": str(org)})
        assert CALLS["sweep"] == [(org, None)]

    def test_sweep_without_a_reason_refuses_to_bypass(self):
        result = sweep_no_reason_probe.apply(throw=False)
        assert isinstance(result.result, MissingOrgIdError)
        assert "sweep_no_reason" not in CALLS

    def test_plain_task_gets_no_bypass(self):
        @celery_app.task(name="p23.probe.plain")
        def plain() -> None:
            _record("plain", get_bypass_reason())

        plain.apply()
        assert CALLS["plain"] == [None]


# ---------------------------------------------------------------------------
# Retries: transient only, backoff with jitter, bounded
# ---------------------------------------------------------------------------


class TestRetryPolicy:
    def test_transient_error_is_retried_up_to_max_retries(self):
        result = transient_probe.apply(throw=False)
        assert CALLS["transient"] == [0, 1, 2]  # first try + 2 retries
        assert result.failed()
        assert isinstance(result.result, OperationalError)

    def test_permanent_error_is_not_retried(self):
        result = permanent_probe.apply(throw=False)
        assert CALLS["permanent"] == [0]
        assert isinstance(result.result, ValueError)

    def test_explicit_retry_of_a_permanent_error_is_refused(self):
        result = blanket_retry_probe.apply(throw=False)
        assert CALLS["blanket"] == [0]
        assert isinstance(result.result, KeyError)

    def test_transient_error_then_success(self):
        result = flaky_once_probe.apply()
        assert result.get() == "ok"
        assert CALLS["flaky_once"] == [0, 1]

    def test_task_declared_domain_error_is_transient_for_that_task(self):
        domain_transient_probe.apply(throw=False)
        assert CALLS["domain"] == [0, 1]

    def test_max_retries_none_is_bounded(self):
        unbounded_probe.apply(throw=False)
        assert CALLS["unbounded"] == [0, 1, 2, 3]  # DEFAULT_MAX_RETRIES = 3

    def test_retry_uses_jittered_exponential_countdown(self, monkeypatch):
        seen: list[dict] = []

        def fake_retry(self, *args, **kwargs):
            seen.append(kwargs)
            raise Retry()

        monkeypatch.setattr(CeleryTask, "retry", fake_retry)
        flaky = celery_app.tasks["p23.probe.flaky_once"]
        flaky.push_request(retries=2, id="t-1", is_eager=True)
        try:
            with pytest.raises(Retry):
                flaky.retry(exc=ConnectionError("down"))
        finally:
            flaky.pop_request()
        countdown = seen[0]["countdown"]
        base = float(flaky.default_retry_delay)
        assert base * 4 / 2 <= countdown <= base * 4  # retries=2 -> exp = base * 2**2
        assert seen[0]["max_retries"] == 3

    def test_backoff_grows_and_is_capped(self):
        rng = random.Random(7)
        values = [backoff_countdown(n, base=10, cap=100, rng=rng) for n in range(8)]
        assert 5 <= values[0] <= 10
        assert 20 <= values[2] <= 40
        assert all(v <= 100 for v in values)
        assert values[-1] >= 50  # capped exp=100 -> [50, 100]

    def test_backoff_has_jitter(self):
        samples = {round(backoff_countdown(3, base=30), 6) for _ in range(20)}
        assert len(samples) > 1


class TestTransientClassification:
    @pytest.mark.parametrize(
        "exc",
        [
            ConnectionError("x"),
            TimeoutError("x"),
            OperationalError("SELECT 1", {}, Exception("gone")),
            httpx.ReadTimeout("slow"),
            TransientTaskError("ask"),
        ],
    )
    def test_transient(self, exc):
        assert is_transient(exc)

    @pytest.mark.parametrize("exc", [ValueError("x"), KeyError("x"), PermanentTaskError("x"), MissingOrgIdError("x")])
    def test_permanent(self, exc):
        assert not is_transient(exc)

    def test_wrapped_transient_cause_counts(self):
        try:
            try:
                raise ConnectionError("down")
            except ConnectionError as inner:
                raise RuntimeError("wrapper") from inner
        except RuntimeError as outer:
            assert is_transient(outer)

    def test_permanent_in_chain_wins(self):
        try:
            try:
                raise ConnectionError("down")
            except ConnectionError as inner:
                raise PermanentTaskError("give up") from inner
        except PermanentTaskError as outer:
            assert not is_transient(outer)


# ---------------------------------------------------------------------------
# Dead-letter routing
# ---------------------------------------------------------------------------


class TestDeadLetterRouting:
    def test_exhausted_task_lands_in_the_dlq(self):
        org_kwargs: dict = {}
        transient_probe.apply(throw=False, task_id="exhaust-1", **org_kwargs)
        [dl] = _dead_letters()
        assert dl.source_type == "task"
        assert dl.source_name == "p23.probe.transient"
        assert dl.payload["task_id"] == "exhaust-1"
        assert dl.payload["reason"] == "retries_exhausted"
        assert dl.error_type == "OperationalError"
        assert dl.retry_count == 2 and dl.max_retries == 2
        assert dl.status == "pending"

    def test_permanent_failure_lands_in_the_dlq_at_once(self):
        permanent_probe.apply(throw=False)
        [dl] = _dead_letters()
        assert dl.payload["reason"] == "permanent_error"
        assert dl.retry_count == 0

    def test_dead_letter_records_the_org(self):
        @celery_app.task(name="p23.probe.org_fails", base=OrgScopedTask, bind=True)
        def org_fails(self, org_id: str) -> None:
            raise ValueError("nope")

        org = str(uuid.uuid4())
        org_fails.apply(kwargs={"org_id": org}, throw=False)
        [dl] = _dead_letters()
        assert dl.org_id == org
        assert dl.payload["kwargs"] == {"org_id": org}

    def test_success_and_retry_are_not_dead_lettered(self):
        flaky_once_probe.apply()
        assert _dead_letters() == []

    def test_a_broken_dlq_store_does_not_hide_the_failure(self, monkeypatch):
        from app.tasks import dead_letter

        def broken() -> Any:
            raise ConnectionError("redis down")

        monkeypatch.setattr(dead_letter, "get_dead_letter_queue", broken)
        result = permanent_probe.apply(throw=False)
        assert isinstance(result.result, ValueError)


# ---------------------------------------------------------------------------
# Idempotent redelivery (acks_late)
# ---------------------------------------------------------------------------


class TestIdempotentRedelivery:
    def test_redelivered_message_does_not_repeat_the_side_effect(self):
        first = side_effect_probe.apply(args=["a"], task_id="msg-1")
        second = side_effect_probe.apply(args=["a"], task_id="msg-1")
        assert first.get() == "a"
        assert second.get() == {
            "status": "duplicate_delivery",
            "task": "p23.probe.side_effect",
            "idempotency_key": "msg-1",
        }
        assert CALLS["side_effect"] == ["a"]

    def test_distinct_messages_both_run(self):
        side_effect_probe.apply(args=["a"], task_id="msg-1")
        side_effect_probe.apply(args=["a"], task_id="msg-2")
        assert CALLS["side_effect"] == ["a", "a"]

    def test_idempotency_key_header_wins_over_the_task_id(self):
        side_effect_probe.apply(args=["a"], task_id="msg-1", headers={"idempotency_key": "k1"})
        side_effect_probe.apply(args=["a"], task_id="msg-1", headers={"idempotency_key": "k2"})
        side_effect_probe.apply(args=["a"], task_id="msg-9", headers={"idempotency_key": "k1"})
        assert CALLS["side_effect"] == ["a", "a"]

    def test_a_failed_attempt_releases_its_claim_so_the_retry_runs(self):
        flaky_once_probe.apply(task_id="msg-flaky")
        assert CALLS["flaky_once"] == [0, 1]
        assert TaskStateStore().state("p23.probe.flaky_once", "msg-flaky") == "done"

    def test_a_message_held_by_another_worker_is_not_run_twice(self):
        store = TaskStateStore()
        claim = store.claim("p23.probe.side_effect", "msg-busy", lease_seconds=600)
        result = side_effect_probe.apply(args=["a"], task_id="msg-busy", throw=False)
        assert "side_effect" not in CALLS
        assert result.failed()  # retried while held, then gave up (and dead-lettered)
        assert _dead_letters()[0].error_type == "TaskInProgressError"
        store.release(claim)
        side_effect_probe.apply(args=["a"], task_id="msg-busy")
        assert CALLS["side_effect"] == ["a"]

    def test_direct_calls_are_not_deduplicated(self):
        side_effect_probe("a")
        side_effect_probe("a")
        assert CALLS["side_effect"] == ["a", "a"]


class TestStateStore:
    def test_claim_done_running(self):
        store = TaskStateStore(InMemoryRedis())
        first = store.claim("t", "k", lease_seconds=60)
        assert first.state.value == "claimed"
        assert store.claim("t", "k", lease_seconds=60).state.value == "running"
        store.complete(first)
        assert store.claim("t", "k", lease_seconds=60).state.value == "done"

    def test_release_frees_the_key(self):
        store = TaskStateStore(InMemoryRedis())
        claim = store.claim("t", "k", lease_seconds=60)
        store.release(claim)
        assert store.claim("t", "k", lease_seconds=60).state.value == "claimed"

    def test_lease_expires(self, monkeypatch):
        import app.tasks.reliability as reliability

        now = [1000.0]
        monkeypatch.setattr(reliability.time, "monotonic", lambda: now[0])
        store = TaskStateStore(InMemoryRedis())
        store.claim("t", "k", lease_seconds=5)
        now[0] += 6
        assert store.claim("t", "k", lease_seconds=5).state.value == "claimed"

    def test_production_uses_redis_not_memory(self, monkeypatch):
        import app.tasks.reliability as reliability
        from app.config import get_settings

        monkeypatch.setattr(reliability, "_client", None)
        monkeypatch.setattr(get_settings(), "ENVIRONMENT", "production")
        client = reliability.get_task_redis()
        assert not isinstance(client, InMemoryRedis)
        assert type(client).__module__.startswith("redis")


def test_every_app_task_is_a_reliable_task():
    celery_app.loader.import_default_modules()
    plain = [n for n, t in celery_app.tasks.items() if not n.startswith("celery.") and not isinstance(t, ReliableTask)]
    assert plain == []
