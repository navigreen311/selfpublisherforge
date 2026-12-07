"""P-06: webhooks HTTP API, settings webhooks API, and ai_writing producers.

Fails on main: /api/v1/webhooks has no routes there (404), the settings
webhooks API returns a hard-coded row and fake success, and ai_writing emits
no events.
"""

from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import select

from app.core.tenant import tenant_bypass
from app.models.platform import PlatformAuditLog, PlatformEvent
from app.modules.webhooks import service, signing
from app.modules.webhooks.models import WebhookDelivery, WebhookEndpoint
from tests.webhooks_p06.conftest import PINNED_URL, RECEIVER_URL

API = "/api/v1/webhooks"
SETTINGS = "/api/v1/settings/webhooks"


@pytest.fixture
def enqueued(monkeypatch):
    """Record what the request path hands to Celery instead of running it."""
    from app.tasks.webhooks import deliver

    calls: list[dict] = []

    class _Result:
        id = "queued"

    def fake_apply_async(*args, **kwargs):
        calls.append(kwargs)
        return _Result()

    monkeypatch.setattr(deliver, "apply_async", fake_apply_async)
    return calls


async def _create(client, tenant, url=RECEIVER_URL, event_types=("*",)):
    resp = await client.post(
        f"{API}/endpoints", json={"url": url, "event_types": list(event_types)}, headers=tenant.headers
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _deliver_all(db):
    with tenant_bypass("pytest: worker"):
        await service.fan_out(db)
        await db.commit()
        for delivery_id in await service.due_delivery_ids(db):
            await service.attempt_delivery(db, delivery_id)


# ---------------------------------------------------------------------------
# endpoint CRUD
# ---------------------------------------------------------------------------


async def test_create_shows_secret_once_then_never(client, org_a, dns):
    created = await _create(client, org_a, event_types=["book.created", "chapter.*"])
    assert created["secret"].startswith("whsec_")
    assert created["status"] == "active" and created["event_types"] == ["book.created", "chapter.*"]

    listed = (await client.get(f"{API}/endpoints", headers=org_a.headers)).json()
    one = (await client.get(f"{API}/endpoints/{created['id']}", headers=org_a.headers)).json()
    for body in (listed[0], one):
        assert "secret" not in body
        assert created["secret"] not in str(body)
    assert [e["id"] for e in listed] == [created["id"]]


async def test_update_toggle_and_delete(client, org_a, dns):
    created = await _create(client, org_a)
    resp = await client.patch(
        f"{API}/endpoints/{created['id']}",
        json={"is_active": False, "event_types": ["book.*"], "description": "CI hook"},
        headers=org_a.headers,
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "inactive" and resp.json()["event_types"] == ["book.*"]

    resp = await client.delete(f"{API}/endpoints/{created['id']}", headers=org_a.headers)
    assert resp.status_code == 204
    assert (await client.get(f"{API}/endpoints/{created['id']}", headers=org_a.headers)).status_code == 404


async def test_rotate_secret_returns_a_new_secret(client, org_a, dns):
    created = await _create(client, org_a)
    resp = await client.post(
        f"{API}/endpoints/{created['id']}/rotate-secret", json={"overlap_hours": 2}, headers=org_a.headers
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["secret"].startswith("whsec_") and body["secret"] != created["secret"]
    assert body["previous_secret_expires_at"] is not None


async def test_invalid_event_type_is_rejected(client, org_a, dns):
    resp = await client.post(
        f"{API}/endpoints", json={"url": RECEIVER_URL, "event_types": ["Not A Type"]}, headers=org_a.headers
    )
    assert resp.status_code == 422


@pytest.mark.parametrize("url", ["http://127.0.0.1:80/x", "http://169.254.169.254/latest/meta-data/"])
async def test_api_refuses_ssrf_targets(client, org_a, dns, url):
    resp = await client.post(f"{API}/endpoints", json={"url": url, "event_types": ["*"]}, headers=org_a.headers)
    assert resp.status_code == 422
    assert "refused" in resp.text
    created = await _create(client, org_a)
    resp = await client.patch(f"{API}/endpoints/{created['id']}", json={"url": url}, headers=org_a.headers)
    assert resp.status_code == 422


async def test_event_catalogue_lists_other_packages_events(client, org_a):
    resp = await client.get(f"{API}/event-types", headers=org_a.headers)
    assert resp.status_code == 200
    types = {e["type"]: e for e in resp.json()}
    for t in (
        "book.created",
        "chapter.saved",
        "publishing.export.completed",
        "publishing.listing.status_changed",
        "royalties.import.completed",
        "agent.task.completed",
        "agent.task.failed",
        "project.created",
        "webhook.test",
    ):
        assert t in types
    assert types["royalties.import.completed"]["emitted_by"].startswith("P-05")


async def test_audit_entries_without_secrets(client, db_session, org_a, dns):
    created = await _create(client, org_a)
    await client.post(f"{API}/endpoints/{created['id']}/rotate-secret", headers=org_a.headers)
    with tenant_bypass("pytest"):
        rows = (
            (await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action.like("webhook.%"))))
            .scalars()
            .all()
        )
    assert [r.action for r in rows] == ["webhook.created", "webhook.secret_rotated"]
    assert all("whsec_" not in str(r.metadata_) for r in rows)


# ---------------------------------------------------------------------------
# send test event: queued, never inline
# ---------------------------------------------------------------------------


async def test_send_test_event_returns_before_delivery(client, db_session, org_a, receiver, enqueued):
    route = receiver.post(PINNED_URL).mock(return_value=httpx.Response(200))
    created = await _create(client, org_a)

    resp = await client.post(f"{API}/endpoints/{created['id']}/test", headers=org_a.headers)
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "pending"
    # The request made no HTTP call; it handed the delivery to Celery.
    assert route.call_count == 0
    # P-23: the per-delivery task is org-scoped, so the message names the org.
    assert enqueued == [{"kwargs": {"delivery_id": body["delivery_id"], "org_id": str(org_a.org_id)}}]

    # The worker then delivers it, and the log shows the attempt.
    with tenant_bypass("pytest: worker"):
        await service.attempt_delivery(db_session, uuid.UUID(body["delivery_id"]))
    assert route.call_count == 1
    assert signing.verify_signature(
        created["secret"], route.calls[0].request.headers["x-spf-signature"], route.calls[0].request.content
    )
    page = (await client.get(f"{API}/endpoints/{created['id']}/deliveries", headers=org_a.headers)).json()
    assert page["total"] == 1 and page["items"][0]["status"] == "succeeded"
    detail = (await client.get(f"{API}/deliveries/{body['delivery_id']}", headers=org_a.headers)).json()
    assert detail["event_type"] == "webhook.test"
    assert detail["payload"]["data"]["endpoint_id"] == created["id"]
    assert [(a["attempt_number"], a["status_code"], a["success"]) for a in detail["attempts"]] == [(1, 200, True)]
    assert detail["attempts"][0]["latency_ms"] is not None


async def test_delivery_log_filters_and_paginates(client, db_session, org_a, receiver, enqueued):
    receiver.post(PINNED_URL).mock(side_effect=[httpx.Response(200), httpx.Response(500)])
    created = await _create(client, org_a)
    for _ in range(2):
        await client.post(f"{API}/endpoints/{created['id']}/test", headers=org_a.headers)
    await _deliver_all(db_session)
    url = f"{API}/endpoints/{created['id']}/deliveries"
    assert (await client.get(url, params={"status": "failed"}, headers=org_a.headers)).json()["total"] == 1
    assert (await client.get(url, params={"status": "succeeded"}, headers=org_a.headers)).json()["total"] == 1
    page = (await client.get(url, params={"limit": 1}, headers=org_a.headers)).json()
    assert page["total"] == 2 and len(page["items"]) == 1
    assert (await client.get(url, params={"status": "bogus"}, headers=org_a.headers)).status_code == 422


# ---------------------------------------------------------------------------
# two organizations over HTTP
# ---------------------------------------------------------------------------


async def test_org_b_gets_404_for_everything_of_org_a(client, db_session, org_a, org_b, receiver, enqueued):
    receiver.post(PINNED_URL).mock(return_value=httpx.Response(200))
    created = await _create(client, org_a)
    test = (await client.post(f"{API}/endpoints/{created['id']}/test", headers=org_a.headers)).json()
    await _deliver_all(db_session)
    eid, did = created["id"], test["delivery_id"]
    enqueued.clear()

    b = org_b.headers
    assert (await client.get(f"{API}/endpoints", headers=b)).json() == []
    for method, path, kwargs in [
        ("get", f"{API}/endpoints/{eid}", {}),
        ("patch", f"{API}/endpoints/{eid}", {"json": {"is_active": False}}),
        ("delete", f"{API}/endpoints/{eid}", {}),
        ("post", f"{API}/endpoints/{eid}/rotate-secret", {}),
        ("post", f"{API}/endpoints/{eid}/test", {}),
        ("get", f"{API}/endpoints/{eid}/deliveries", {}),
        ("get", f"{API}/deliveries/{did}", {}),
        ("patch", f"{SETTINGS}/{eid}", {"json": {"status": "inactive"}}),
        ("delete", f"{SETTINGS}/{eid}", {}),
        ("post", f"{SETTINGS}/{eid}/test", {}),
    ]:
        resp = await getattr(client, method)(path, headers=b, **kwargs)
        assert resp.status_code == 404, (method, path, resp.status_code)
    assert enqueued == []
    # Org A's endpoint is untouched and still listed for org A.
    mine = (await client.get(f"{API}/endpoints/{eid}", headers=org_a.headers)).json()
    assert mine["status"] == "active"
    assert (await client.get(SETTINGS, headers=b)).json() == []


# ---------------------------------------------------------------------------
# settings webhooks API: real data now
# ---------------------------------------------------------------------------


async def test_settings_webhooks_api_returns_real_data(client, db_session, org_a, dns, enqueued):
    assert (await client.get(SETTINGS, headers=org_a.headers)).json() == []  # main returned a fake row

    resp = await client.post(SETTINGS, json={"url": RECEIVER_URL, "events": ["book.created"]}, headers=org_a.headers)
    assert resp.status_code == 201
    created = resp.json()
    assert created["secret"].startswith("whsec_")
    assert created["events"] == ["book.created"] and created["status"] == "active"

    listed = (await client.get(SETTINGS, headers=org_a.headers)).json()
    assert [w["id"] for w in listed] == [created["id"]] and "secret" not in listed[0]
    # The same row the webhooks API manages.
    assert (await client.get(f"{API}/endpoints/{created['id']}", headers=org_a.headers)).status_code == 200

    resp = await client.patch(f"{SETTINGS}/{created['id']}", json={"status": "inactive"}, headers=org_a.headers)
    assert resp.status_code == 200 and resp.json()["status"] == "inactive"
    with tenant_bypass("pytest"):
        row = await db_session.get(WebhookEndpoint, uuid.UUID(created["id"]))
        await db_session.refresh(row)
    assert row.is_active is False

    resp = await client.post(f"{SETTINGS}/{created['id']}/test", headers=org_a.headers)
    assert resp.status_code == 202
    assert resp.json()["queued"] is True and "success" not in resp.json()
    assert enqueued == [{"kwargs": {"delivery_id": resp.json()["delivery_id"], "org_id": str(org_a.org_id)}}]

    assert (await client.delete(f"{SETTINGS}/{created['id']}", headers=org_a.headers)).status_code == 200
    assert (await client.delete(f"{SETTINGS}/{created['id']}", headers=org_a.headers)).status_code == 404
    assert (await client.get(SETTINGS, headers=org_a.headers)).json() == []


async def test_settings_create_refuses_ssrf(client, org_a, dns):
    resp = await client.post(
        SETTINGS, json={"url": "http://169.254.169.254/", "events": ["book.created"]}, headers=org_a.headers
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# ai_writing producers: events land in the outbox; nothing is sent inline
# ---------------------------------------------------------------------------


async def test_book_created_and_chapter_saved_reach_the_outbox(client, db_session, org_a, receiver):
    route = receiver.post(PINNED_URL).mock(return_value=httpx.Response(200))
    created = await _create(client, org_a, event_types=["book.created", "chapter.saved"])

    resp = await client.post("/api/v1/books", json={"title": "Dune"}, headers=org_a.headers)
    assert resp.status_code == 201, resp.text
    book_id = resp.json()["id"]
    resp = await client.post(
        f"/api/v1/books/{book_id}/manuscript/chapters", json={"title": "One", "content": "a b c"}, headers=org_a.headers
    )
    assert resp.status_code == 201, resp.text
    chapter_id = resp.json()["id"]
    resp = await client.put(
        f"/api/v1/books/{book_id}/manuscript/chapters/{chapter_id}",
        json={"content": "a b c d e"},
        headers=org_a.headers,
    )
    assert resp.status_code == 200, resp.text

    # The requests returned without sending anything.
    assert route.call_count == 0
    with tenant_bypass("pytest"):
        events = (await db_session.execute(select(PlatformEvent).order_by(PlatformEvent.created_at))).scalars().all()
    assert [(e.event_type, e.org_id) for e in events] == [
        ("book.created", org_a.org_id),
        ("chapter.saved", org_a.org_id),
        ("chapter.saved", org_a.org_id),
    ]
    assert events[0].payload["book_id"] == book_id and events[0].payload["title"] == "Dune"
    assert events[1].payload == {
        "book_id": book_id,
        "chapter_id": chapter_id,
        "title": "One",
        "word_count": 3,
        "created": True,
    }
    assert events[2].payload["word_count"] == 5 and events[2].payload["created"] is False
    assert "content" not in events[2].payload

    await _deliver_all(db_session)
    assert route.call_count == 3
    # Delivery order is not guaranteed (documented); the set of events is.
    assert sorted(c.request.headers["x-spf-event-id"] for c in route.calls) == sorted(str(e.id) for e in events)
    for call in route.calls:
        assert signing.verify_signature(
            created["secret"], call.request.headers["x-spf-signature"], call.request.content
        )
    with tenant_bypass("pytest"):
        assert len((await db_session.execute(select(WebhookDelivery))).scalars().all()) == 3


async def test_writer_role_cannot_manage_webhooks(client, db_session, org_a):
    from datetime import UTC, datetime, timedelta

    from app.core.security import create_access_token, hash_password
    from app.models.user import User, UserSession

    user = User(
        id=uuid.uuid4(),
        org_id=org_a.org_id,
        email="writer@org-a.test",
        password_hash=hash_password("x-not-real"),
        name="Writer",
        role="writer",
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    login = UserSession(id=uuid.uuid4(), user_id=user.id, expires_at=datetime.now(UTC) + timedelta(days=1))
    db_session.add(login)
    await db_session.commit()
    token = create_access_token(
        {"sub": str(user.id), "org_id": str(org_a.org_id), "role": "writer", "sid": str(login.id)}
    )
    headers = {"Authorization": f"Bearer {token}"}
    assert (await client.get(f"{API}/endpoints", headers=headers)).status_code == 403
    assert (
        await client.post(f"{API}/endpoints", json={"url": RECEIVER_URL, "event_types": ["*"]}, headers=headers)
    ).status_code == 403
