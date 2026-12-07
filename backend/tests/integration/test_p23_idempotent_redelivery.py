"""P-23: a redelivered message does not repeat side effects, per task family.

With ``task_acks_late`` the broker redelivers a message whose ack was lost
(worker killed after the work, before the ack). Each test delivers the same
message twice -- same task id, same arguments, through Celery's eager tracer
-- with the family's side effect replaced by a counter, and asserts the side
effect happened once. A different message (new task id) still runs.

Fails on main: nothing deduplicates deliveries, so every second delivery
runs the body again (the counter reaches 2).
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.tasks.reliability import InMemoryRedis, set_task_redis

ORG = str(uuid.uuid4())


@pytest.fixture(autouse=True)
def _fresh_task_state():
    previous = set_task_redis(InMemoryRedis())
    yield
    set_task_redis(previous)


def _deliver_twice(task: Any, *, args: tuple = (), kwargs: dict | None = None, task_id: str | None = None):
    task_id = task_id or f"msg-{uuid.uuid4()}"
    first = task.apply(args=args, kwargs=kwargs or {}, task_id=task_id, throw=True).get()
    second = task.apply(args=args, kwargs=kwargs or {}, task_id=task_id, throw=True).get()
    return first, second


def _counting_runner(calls: list, result: Any):
    """Replace a module's ``_run``/``_run_async`` helper: count, close the coroutine."""

    def runner(coro):
        coro.close()
        calls.append(1)
        return result

    return runner


def _assert_duplicate(second: Any, task: Any) -> None:
    assert second["status"] == "duplicate_delivery"
    assert second["task"] == task.name


def test_export_finalize_is_not_repeated(monkeypatch):
    from app.tasks import publishing_ops

    calls: list = []
    monkeypatch.setattr(publishing_ops, "_run", _counting_runner(calls, {"status": "completed"}))
    task = publishing_ops.task_finalize_export
    first, second = _deliver_twice(task, kwargs={"export_id": str(uuid.uuid4()), "org_id": ORG, "payload": {}})
    assert first == {"status": "completed"}
    _assert_duplicate(second, task)
    assert calls == [1]

    task.apply(kwargs={"export_id": str(uuid.uuid4()), "org_id": ORG, "payload": {}}, task_id="another")
    assert calls == [1, 1]


def test_royalty_import_is_not_repeated(monkeypatch):
    from app.tasks import analytics

    calls: list = []
    monkeypatch.setattr(analytics, "_run_async", _counting_runner(calls, {"records_created": 3}))
    task = analytics.import_royalties_task
    _first, second = _deliver_twice(task, kwargs={"org_id": ORG, "platform": "kdp", "csv_text": "a,b\n1,2\n"})
    _assert_duplicate(second, task)
    assert calls == [1]


def test_royalty_sync_is_not_repeated(monkeypatch):
    from app.tasks import analytics

    calls: list = []
    monkeypatch.setattr(analytics, "_run_async", _counting_runner(calls, {"status": "completed"}))
    _first, second = _deliver_twice(analytics.royalty_sync, kwargs={"org_id": ORG})
    _assert_duplicate(second, analytics.royalty_sync)
    assert calls == [1]


def test_webhook_delivery_attempt_is_not_repeated(monkeypatch):
    from app.tasks import webhooks

    calls: list = []
    outcome = SimpleNamespace(attempted=True, status="delivered", status_code=200, retry_in=None)
    monkeypatch.setattr(webhooks, "_run_async", _counting_runner(calls, outcome))
    task = webhooks.deliver
    first, second = _deliver_twice(task, kwargs={"delivery_id": str(uuid.uuid4()), "org_id": ORG})
    assert first["status"] == "delivered"
    _assert_duplicate(second, task)
    assert calls == [1]


def test_notification_email_is_not_sent_twice(monkeypatch):
    from app.modules.notifications import email
    from app.tasks import notifications

    sent: list[str] = []
    monkeypatch.setattr(email, "send_transactional_email", lambda to, template, ctx=None: sent.append(to) or True)
    task = notifications.send_email_task
    _first, second = _deliver_twice(task, kwargs={"to_email": "reader@example.com", "template_name": "welcome"})
    _assert_duplicate(second, task)
    assert sent == ["reader@example.com"]


def test_deferred_notification_delivery_is_not_repeated(monkeypatch):
    import app.database
    from app.modules.notifications import service

    delivered: list[str] = []

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def commit(self):
            return None

    async def fake_deliver(session, snapshot, **_kw):
        delivered.append(snapshot["id"])
        return "delivered"

    monkeypatch.setattr(app.database, "async_session", _Session)
    monkeypatch.setattr(service, "deliver_deferred", fake_deliver)
    from app.modules.notifications.tasks import deliver_deferred_task

    snapshot = {"id": str(uuid.uuid4()), "org_id": ORG, "user_id": str(uuid.uuid4())}
    _first, second = _deliver_twice(deliver_deferred_task, kwargs={"notification": snapshot})
    _assert_duplicate(second, deliver_deferred_task)
    assert delivered == [snapshot["id"]]


def test_in_app_notification_is_not_created_twice(monkeypatch):
    import app.database
    from app.modules.notifications import service

    created: list[str] = []

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def commit(self):
            return None

    async def fake_create(session, payload):
        created.append(payload.title)
        return SimpleNamespace(id=uuid.uuid4())

    monkeypatch.setattr(app.database, "async_session", _Session)
    monkeypatch.setattr(service, "create_notification", fake_create)
    from app.tasks.notifications import create_in_app_notification_task as task

    kwargs = {
        "user_id": str(uuid.uuid4()),
        "org_id": ORG,
        "notification_type": "info",
        "title": "Done",
        "message": "Your export is ready",
    }
    _first, second = _deliver_twice(task, kwargs=kwargs)
    _assert_duplicate(second, task)
    assert created == ["Done"]


def test_agent_task_is_not_executed_twice(monkeypatch):
    from app.tasks import agent_system

    calls: list = []
    monkeypatch.setattr(agent_system, "_run_async", _counting_runner(calls, {"status": "completed"}))
    task = agent_system.execute_agent_task
    _first, second = _deliver_twice(task, args=(str(uuid.uuid4()), "writer"), kwargs={"org_id": ORG})
    _assert_duplicate(second, task)
    assert calls == [1]


def test_agent_rerun_with_the_same_celery_id_is_not_mistaken_for_a_redelivery(monkeypatch):
    """enqueue_agent_* reuse the Celery id on a re-run; each enqueue sends a fresh key."""
    from app.tasks import agent_system

    calls: list = []
    monkeypatch.setattr(agent_system, "_run_async", _counting_runner(calls, {"status": "completed"}))
    task = agent_system.execute_agent_task
    for key in ("agent-task-1:first-run", "agent-task-1:second-run"):
        task.apply(
            args=["t", "writer"], kwargs={"org_id": ORG}, task_id="agent-task-1", headers={"idempotency_key": key}
        )
    assert calls == [1, 1]


def test_agent_workflow_is_not_executed_twice(monkeypatch):
    from app.tasks import agent_system

    calls: list = []
    monkeypatch.setattr(agent_system, "_run_async", _counting_runner(calls, {"status": "running"}))
    task = agent_system.execute_agent_workflow
    _first, second = _deliver_twice(task, args=(str(uuid.uuid4()), "writer"), kwargs={"org_id": ORG})
    _assert_duplicate(second, task)
    assert calls == [1]


def test_proof_order_poll_is_not_repeated(monkeypatch):
    from app.tasks import proof_orders

    calls: list = []
    monkeypatch.setattr(proof_orders, "_run_async", _counting_runner(calls, {"polled": 1}))
    task = proof_orders.poll_proof_orders
    _first, second = _deliver_twice(task, kwargs={"order_id": str(uuid.uuid4()), "org_id": ORG})
    _assert_duplicate(second, task)
    assert calls == [1]


def test_privacy_export_is_not_repeated(monkeypatch):
    from app.tasks import privacy

    calls: list = []
    monkeypatch.setattr(privacy, "_run_async", _counting_runner(calls, {"request_id": "r", "status": "ready"}))
    task = privacy.export_user_data
    _first, second = _deliver_twice(task, kwargs={"request_id": str(uuid.uuid4()), "org_id": ORG})
    _assert_duplicate(second, task)
    assert calls == [1]


def test_privacy_erase_is_not_repeated(monkeypatch):
    from app.tasks import privacy

    calls: list = []
    rid = str(uuid.uuid4())
    monkeypatch.setattr(privacy, "_run_async", _counting_runner(calls, {"results": {rid: "completed"}}))
    task = privacy.erase_user
    _first, second = _deliver_twice(task, kwargs={"request_id": rid, "org_id": ORG})
    _assert_duplicate(second, task)
    assert calls == [1]


def test_a_failed_delivery_is_not_recorded_as_done(monkeypatch):
    """If the first delivery fails for good, a later redelivery is allowed to run."""
    from app.tasks import privacy

    attempts: list = []

    def runner(coro):
        coro.close()
        attempts.append(1)
        if len(attempts) == 1:
            raise ValueError("bad bundle")  # permanent: not retried, claim released
        return {"request_id": "r", "status": "ready"}

    monkeypatch.setattr(privacy, "_run_async", runner)
    task = privacy.export_user_data
    kwargs = {"request_id": str(uuid.uuid4()), "org_id": ORG}
    failed = task.apply(kwargs=kwargs, task_id="msg-x", throw=False)
    assert failed.failed()
    assert task.apply(kwargs=kwargs, task_id="msg-x", throw=True).get()["status"] == "ready"
    assert attempts == [1, 1]
