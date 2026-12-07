"""Q-04: the dead-letter queue has a reader -- list, inspect, replay, discard.

Fails on main: no route reads ``app.tasks.dead_letter`` (every call here is
404), so a task that failed for good could only be found in Redis by hand.

Every route is platform-admin only (DLQ entries span orgs): an org owner gets
403. Payloads are redacted on the way out. Replay re-enqueues the original
task with its original arguments and a NEW idempotency key, once.
"""

from __future__ import annotations

import time
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from app.config import get_settings
from app.models.platform import PlatformAuditLog
from app.models.user import User
from app.modules.admin import dead_letters
from app.tasks import celery_app
from app.tasks.base import ReliableTask
from app.tasks.dead_letter import DeadLetter, get_dead_letter_queue, record_task_failure
from app.tasks.reliability import ClaimState, InMemoryRedis, TaskStateStore, set_task_redis

ADMIN = f"{get_settings().API_V1_PREFIX}/admin"


@pytest.fixture(autouse=True)
def redis():
    client = InMemoryRedis()
    previous = set_task_redis(client)
    yield client
    set_task_redis(previous)


@pytest_asyncio.fixture
async def platform_admin(db_session, org_a):
    await db_session.execute(update(User).where(User.id == org_a.user_id).values(is_platform_admin=True))
    await db_session.commit()
    return org_a


class Broker:
    def __init__(self):
        self.sent: list[dict] = []
        self.down = False

    def send_task(self, name, args=None, kwargs=None, headers=None, **_):
        if self.down:
            raise ConnectionError("broker unreachable")
        task_id = str(uuid.uuid4())
        self.sent.append({"name": name, "args": args, "kwargs": kwargs, "headers": headers, "id": task_id})
        return type("AsyncResult", (), {"id": task_id})()


@pytest.fixture
def broker(monkeypatch):
    b = Broker()
    monkeypatch.setattr(celery_app, "send_task", b.send_task)
    return b


def _fail(task_name="privacy.export", *, org_id=None, kwargs=None, args=None, exc=None, task_id=None) -> str:
    dl_id = record_task_failure(
        task_name=task_name,
        task_id=task_id or str(uuid.uuid4()),
        args=args or [],
        kwargs=kwargs if kwargs is not None else {"request_id": str(uuid.uuid4()), "org_id": org_id},
        exc=exc or ValueError("bad input"),
        retries=0,
        max_retries=3,
        org_id=org_id,
        permanent=True,
    )
    assert dl_id
    return dl_id


async def _audits(db, action):
    return (await db.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == action))).scalars().all()


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_org_owner_gets_403_on_every_dlq_route(client, platform_admin, org_b, broker):
    dl_id = _fail(org_id=str(org_b.org_id))  # even an entry of org B's own
    calls = [
        ("get", f"{ADMIN}/dead-letters"),
        ("get", f"{ADMIN}/dead-letters/{dl_id}"),
        ("post", f"{ADMIN}/dead-letters/{dl_id}/replay"),
        ("post", f"{ADMIN}/dead-letters/{dl_id}/discard"),
    ]
    for method, url in calls:
        resp = await getattr(client, method)(url, headers=org_b.headers)
        assert resp.status_code == 403, (url, resp.text)
    assert broker.sent == []
    assert get_dead_letter_queue().get(dl_id).status == "pending"
    # The platform admin can read it.
    assert (await client.get(f"{ADMIN}/dead-letters/{dl_id}", headers=platform_admin.headers)).status_code == 200


# ---------------------------------------------------------------------------
# List and get
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_is_paginated_newest_first_and_filters_by_status(client, platform_admin, broker):
    ids = []
    base = time.time() - 100
    for i in range(5):  # distinct, increasing timestamps
        dl = DeadLetter(source_type="task", source_name="privacy.export", created_at=base + i, payload={"args": []})
        ids.append(get_dead_letter_queue().add(dl))
    h = platform_admin.headers

    page1 = (await client.get(f"{ADMIN}/dead-letters", params={"limit": 2}, headers=h)).json()
    assert page1["total"] == 5
    assert [i["id"] for i in page1["items"]] == [ids[4], ids[3]]
    page2 = (await client.get(f"{ADMIN}/dead-letters", params={"limit": 2, "offset": 2}, headers=h)).json()
    assert [i["id"] for i in page2["items"]] == [ids[2], ids[1]]

    assert (await client.post(f"{ADMIN}/dead-letters/{ids[3]}/discard", headers=h)).status_code == 200
    pending = (await client.get(f"{ADMIN}/dead-letters", params={"status": "pending", "limit": 2}, headers=h)).json()
    assert pending["total"] == 4
    assert [i["id"] for i in pending["items"]] == [ids[4], ids[2]]  # filtered before paging
    discarded = (await client.get(f"{ADMIN}/dead-letters", params={"status": "discarded"}, headers=h)).json()
    assert [i["id"] for i in discarded["items"]] == [ids[3]]

    bad = await client.get(f"{ADMIN}/dead-letters", params={"status": "whatever"}, headers=h)
    assert bad.status_code == 422


@pytest.mark.asyncio
async def test_get_one_and_404(client, platform_admin):
    dl_id = _fail("marketing.send_scheduled_emails", org_id=str(platform_admin.org_id))
    h = platform_admin.headers
    body = (await client.get(f"{ADMIN}/dead-letters/{dl_id}", headers=h)).json()
    assert body["source_name"] == "marketing.send_scheduled_emails"
    assert body["status"] == "pending"
    assert body["error_type"] == "ValueError"
    assert body["payload"]["reason"] == "permanent_error"
    assert (await client.get(f"{ADMIN}/dead-letters/{uuid.uuid4()}", headers=h)).status_code == 404
    assert (await client.get(f"{ADMIN}/dead-letters/not-a-uuid", headers=h)).status_code == 422


@pytest.mark.asyncio
async def test_secrets_are_redacted_in_payload_and_error(client, platform_admin):
    dl_id = _fail(
        "webhooks.deliver",
        kwargs={
            "url": "https://hooks.example.com/x?token=abc123",
            "password": "hunter2",
            "headers": {"Authorization": "Bearer sk-live-XYZ", "X-Api-Key": "k-999", "Accept": "json"},
            "nested": [{"refresh_token": "rt-1", "name": "kept"}],
            "org_id": None,
        },
        exc=RuntimeError("login failed: password=hunter2 with Bearer eyJhbGciOi.payload.sig"),
    )
    raw = (await client.get(f"{ADMIN}/dead-letters/{dl_id}", headers=platform_admin.headers)).text
    for secret in ("hunter2", "sk-live-XYZ", "k-999", "rt-1", "abc123", "eyJhbGciOi"):
        assert secret not in raw, secret
    body = (await client.get(f"{ADMIN}/dead-letters/{dl_id}", headers=platform_admin.headers)).json()
    kwargs = body["payload"]["kwargs"]
    assert kwargs["password"] == dead_letters.REDACTED
    assert kwargs["headers"]["Accept"] == "json"
    assert kwargs["nested"][0]["name"] == "kept"
    assert "password=[REDACTED]" in body["error_message"]
    # The stored entry is unchanged: replay needs the real arguments.
    assert get_dead_letter_queue().get(dl_id).payload["kwargs"]["password"] == "hunter2"


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_replay_reenqueues_original_args_with_a_new_key_once(client, db_session, platform_admin, broker):
    org = str(platform_admin.org_id)
    original_task_id = str(uuid.uuid4())
    kwargs = {"request_id": str(uuid.uuid4()), "org_id": org}
    dl_id = _fail("privacy.export", org_id=org, kwargs=kwargs, args=["positional"], task_id=original_task_id)
    # The original delivery's idempotency claim is "done" (as after a finished attempt).
    store = TaskStateStore()
    store.complete(store.claim("privacy.export", original_task_id, 60))

    resp = await client.post(f"{ADMIN}/dead-letters/{dl_id}/replay", headers=platform_admin.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert len(broker.sent) == 1
    sent = broker.sent[0]
    assert sent["name"] == "privacy.export"
    assert sent["args"] == ["positional"]
    assert sent["kwargs"] == kwargs
    new_key = sent["headers"]["idempotency_key"]
    assert new_key == body["idempotency_key"]
    assert new_key != original_task_id
    # The worker will run the body: the new key is unclaimed, the old one is done.
    assert store.claim("privacy.export", new_key, 60).state is ClaimState.CLAIMED
    assert store.claim("privacy.export", original_task_id, 60).state is ClaimState.DONE

    assert body["task_id"] == sent["id"]
    assert body["dead_letter"]["status"] == "retried"
    assert body["dead_letter"]["replay_task_id"] == sent["id"]
    assert body["dead_letter"]["resolved_by"] == str(platform_admin.user_id)

    audits = await _audits(db_session, "admin.dlq_replayed")
    assert len(audits) == 1
    assert audits[0].target_id == dl_id
    assert str(audits[0].org_id) == org
    assert audits[0].metadata_["new_task_id"] == sent["id"]

    # A second replay is refused: one entry, one replay.
    again = await client.post(f"{ADMIN}/dead-letters/{dl_id}/replay", headers=platform_admin.headers)
    assert again.status_code == 409
    assert len(broker.sent) == 1


@pytest.mark.asyncio
async def test_replay_with_broker_down_is_503_and_entry_stays_pending(client, db_session, platform_admin, broker):
    dl_id = _fail()
    broker.down = True
    resp = await client.post(f"{ADMIN}/dead-letters/{dl_id}/replay", headers=platform_admin.headers)
    assert resp.status_code == 503
    assert get_dead_letter_queue().get(dl_id).status == "pending"
    assert await _audits(db_session, "admin.dlq_replayed") == []
    broker.down = False  # and it can be retried once the broker is back
    assert (
        await client.post(f"{ADMIN}/dead-letters/{dl_id}/replay", headers=platform_admin.headers)
    ).status_code == 200


@pytest.mark.asyncio
async def test_events_are_not_replayable_and_unknown_is_404(client, platform_admin, broker):
    event = DeadLetter(source_type="event", source_name="book.published", payload={"x": 1})
    get_dead_letter_queue().add(event)
    h = platform_admin.headers
    assert (await client.post(f"{ADMIN}/dead-letters/{event.id}/replay", headers=h)).status_code == 409
    assert (await client.post(f"{ADMIN}/dead-letters/{uuid.uuid4()}/replay", headers=h)).status_code == 404
    assert broker.sent == []


def test_concurrent_resolution_is_refused():
    """Two admins at once: the second cannot take the entry while the first holds it."""
    dl_id = _fail()
    queue = get_dead_letter_queue()
    assert queue.claim_resolution(dl_id)
    with pytest.raises(Exception) as info:
        dead_letters.replay_dead_letter(dl_id, actor_id="admin-2", enqueue=lambda *a: "never")
    assert getattr(info.value, "status_code", None) == 409
    assert queue.get(dl_id).status == "pending"


# ---------------------------------------------------------------------------
# Discard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_discard_records_audit_and_blocks_replay(client, db_session, platform_admin, broker):
    dl_id = _fail(org_id="not-a-uuid")  # a malformed org id must not break the audit row
    h = platform_admin.headers
    resp = await client.post(f"{ADMIN}/dead-letters/{dl_id}/discard", headers=h)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "discarded"
    audits = await _audits(db_session, "admin.dlq_discarded")
    assert [a.target_id for a in audits] == [dl_id]
    assert audits[0].org_id is None

    assert (await client.post(f"{ADMIN}/dead-letters/{dl_id}/replay", headers=h)).status_code == 409
    assert (await client.post(f"{ADMIN}/dead-letters/{dl_id}/discard", headers=h)).status_code == 409
    assert broker.sent == []


# ---------------------------------------------------------------------------
# End to end: a task that fails for good shows up here
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_task_failure_routed_by_reliable_task_is_listed(client, platform_admin):
    @celery_app.task(name="tests.q04_always_fails", base=ReliableTask, bind=True, max_retries=0)
    def always_fails(self, org_id=None, api_token=None):
        raise ValueError("permanent: bad input")

    try:
        always_fails.apply(kwargs={"org_id": str(platform_admin.org_id), "api_token": "tok-SECRET"})
    finally:
        celery_app.tasks.pop("tests.q04_always_fails", None)
    items = (await client.get(f"{ADMIN}/dead-letters", headers=platform_admin.headers)).json()["items"]
    mine = [i for i in items if i["source_name"] == "tests.q04_always_fails"]
    assert len(mine) == 1
    assert mine[0]["payload"]["kwargs"]["api_token"] == dead_letters.REDACTED
