"""Q-04: ``marketing.send_scheduled_emails`` never re-sends to a recipient already reached.

Fails on main: the task marked a template SENT only after the whole recipient
loop, with no per-recipient record. A crash after recipient 2 of 3 (then the
retry), or the sweep enqueueing the sequence again, sent the e-mail to
recipients 1 and 2 a second time. Here each (sequence, e-mail, recipient)
send takes a P-23 claim first.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.models.marketing import EmailSendStatus
from app.tasks import marketing
from app.tasks.reliability import InMemoryRedis, TaskInProgressError, TaskStateStore, set_task_redis

RECIPIENTS = ["ada@example.com", "grace@example.com", "linus@example.com"]


@pytest.fixture(autouse=True)
def redis():
    client = InMemoryRedis()
    previous = set_task_redis(client)
    yield client
    set_task_redis(previous)


class Outbox:
    """Stands in for SendGrid; can fail a recipient once (crash) or always (rejected)."""

    def __init__(self):
        self.sent: list[str] = []
        self.crash_on: set[str] = set()
        self.reject: set[str] = set()

    def __call__(self, *, to_email, template_name, context, subject_override=None):
        if to_email in self.crash_on:
            self.crash_on.discard(to_email)
            raise ConnectionError("SendGrid connection reset")
        if to_email in self.reject:
            return False
        self.sent.append(to_email)
        return True


def _sequence(recipients=RECIPIENTS):
    template = SimpleNamespace(
        id=uuid.uuid4(),
        send_status=EmailSendStatus.SCHEDULED,
        scheduled_at=datetime.now(UTC) - timedelta(minutes=5),
        sent_at=None,
        subject="Launch day",
        template_type=SimpleNamespace(value="welcome"),
        personalization_fields={},
    )
    return SimpleNamespace(
        id=uuid.uuid4(), settings={"recipient_emails": list(recipients)}, emails=[template], sent_count=0
    )


@pytest.fixture
def world(monkeypatch):
    """The task's DB session, service and e-mail sender, all in memory."""
    sequence = _sequence()
    outbox = Outbox()

    class _DB:
        async def commit(self):
            pass

    @asynccontextmanager
    async def _session():
        yield _DB()

    class _Service:
        def __init__(self, db):
            pass

        async def get_email_sequence(self, sequence_id, org_id):
            return sequence

    import app.database
    import app.modules.marketing.service
    import app.modules.notifications.email

    monkeypatch.setattr(app.database, "async_session", _session)
    monkeypatch.setattr(app.modules.marketing.service, "MarketingService", _Service)
    monkeypatch.setattr(app.modules.notifications.email, "send_transactional_email", outbox)
    return SimpleNamespace(sequence=sequence, template=sequence.emails[0], outbox=outbox)


def _run(world):
    return marketing.send_scheduled_emails(str(world.sequence.id), str(uuid.uuid4()))


def test_all_recipients_reached_marks_sent(world):
    result = _run(world)
    assert world.outbox.sent == RECIPIENTS
    assert world.template.send_status == EmailSendStatus.SENT
    assert world.template.sent_at is not None
    assert world.sequence.sent_count == 1
    assert result["recipients_sent"] == 3


def test_crash_midway_then_retry_does_not_resend(world):
    world.outbox.crash_on = {"linus@example.com"}
    with pytest.raises(ConnectionError):
        _run(world)  # called directly, so retry() re-raises the transient error
    assert world.outbox.sent == ["ada@example.com", "grace@example.com"]
    assert world.template.send_status == EmailSendStatus.SCHEDULED

    result = _run(world)  # the retry / redelivery
    # Each recipient got the e-mail exactly once.
    assert sorted(world.outbox.sent) == sorted(RECIPIENTS)
    assert len(world.outbox.sent) == 3
    assert world.template.send_status == EmailSendStatus.SENT
    assert result["recipients_sent"] == 1
    assert result["recipients_skipped"] == 2


def test_a_rejected_recipient_fails_the_template_and_only_they_are_retried(world):
    world.outbox.reject = {"grace@example.com"}
    result = _run(world)
    assert world.outbox.sent == ["ada@example.com", "linus@example.com"]
    assert world.template.send_status == EmailSendStatus.FAILED  # not SENT: one recipient was not reached
    assert world.template.sent_at is None
    assert world.sequence.sent_count == 0
    assert result["failed_count"] == 1

    # An operator reschedules it: only the recipient who never got it is sent to.
    world.outbox.reject = set()
    world.template.send_status = EmailSendStatus.SCHEDULED
    _run(world)
    assert world.outbox.sent == ["ada@example.com", "linus@example.com", "grace@example.com"]
    assert world.template.send_status == EmailSendStatus.SENT


def test_a_recipient_in_flight_elsewhere_is_not_sent_and_the_task_retries(world):
    key = marketing.recipient_claim_key(str(world.sequence.id), str(world.template.id), "grace@example.com")
    TaskStateStore().claim(marketing.RECIPIENT_CLAIM_TASK, key, 300)  # another worker holds it

    with pytest.raises(TaskInProgressError):
        _run(world)
    assert world.outbox.sent == ["ada@example.com", "linus@example.com"]
    assert world.template.send_status == EmailSendStatus.SCHEDULED  # decided on the retry


def test_concurrent_duplicate_task_sends_nothing_twice(world):
    """The sweep enqueues the same sequence again: the second run sends nothing."""
    _run(world)
    world.template.send_status = EmailSendStatus.SCHEDULED  # as if the second run read it before the commit
    _run(world)
    assert world.outbox.sent == RECIPIENTS


def test_claim_keys_hold_no_email_address(world, redis):
    _run(world)
    keys = [k.decode() for k in redis.keys("*")]
    assert len(keys) == 3
    assert not any("@" in k for k in keys)
    assert not any(r.strip().lower() in k.lower() for r in RECIPIENTS for k in keys)
    # Case and whitespace do not make a recipient "new".
    assert marketing.recipient_claim_key("s", "e", " Ada@Example.com ") == marketing.recipient_claim_key(
        "s", "e", "ada@example.com"
    )
