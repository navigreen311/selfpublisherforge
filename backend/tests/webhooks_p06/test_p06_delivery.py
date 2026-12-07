"""P-06: outbox fan-out and signed delivery (service level, real SQLite DB).

Every test here fails on main: ``app.modules.webhooks.service`` /
``signing`` do not exist there (the webhooks module is an empty skeleton).
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select, update

from app.config import get_settings
from app.core.events import emit_event
from app.core.exceptions import ValidationError
from app.core.tenant import tenant_bypass, tenant_context
from app.models.platform import PlatformAuditLog, PlatformEvent
from app.modules.webhooks import service, signing
from app.modules.webhooks.models import (
    DELIVERY_CANCELLED,
    DELIVERY_FAILED,
    DELIVERY_PENDING,
    DELIVERY_SUCCEEDED,
    WebhookDelivery,
    WebhookDeliveryAttempt,
    WebhookEndpoint,
)
from app.modules.webhooks.schemas import EndpointCreate, EndpointUpdate
from tests.webhooks_p06.conftest import PINNED_URL, RECEIVER_HOST, RECEIVER_URL

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


async def _register(db, tenant, url: str = RECEIVER_URL, event_types=("*",)):
    with tenant_context(tenant.org_id):
        endpoint, secret = await service.create_endpoint(
            db, tenant.org_id, tenant.user_id, EndpointCreate(url=url, event_types=list(event_types))
        )
    await db.commit()
    return endpoint, secret


async def _emit(db, org_id, event_type: str = "book.created", payload=None):
    event = await emit_event(db, org_id, event_type, payload or {"book_id": str(uuid.uuid4()), "title": "T"})
    await db.commit()
    return event


async def _fan_out_and_due(db):
    with tenant_bypass("pytest: worker fan-out"):
        created = await service.fan_out(db)
        await db.commit()
        due = await service.due_delivery_ids(db)
    return created, due


async def _attempt(db, delivery_id):
    with tenant_bypass("pytest: worker attempt"):
        return await service.attempt_delivery(db, delivery_id)


async def _make_due(db, delivery_id):
    """Simulate the backoff elapsing."""
    with tenant_bypass("pytest: time passes"):
        delivery = await db.get(WebhookDelivery, delivery_id)
        await db.execute(
            update(WebhookDelivery)
            .where(WebhookDelivery.id == delivery_id, WebhookDelivery.org_id == delivery.org_id)
            .values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db.commit()


async def _attempts(db, delivery_id):
    with tenant_bypass("pytest: read log"):
        rows = await db.execute(
            select(WebhookDeliveryAttempt)
            .where(WebhookDeliveryAttempt.delivery_id == delivery_id)
            .order_by(WebhookDeliveryAttempt.attempt_number)
        )
        return list(rows.scalars().all())


async def _delivery(db, delivery_id):
    with tenant_bypass("pytest: read delivery"):
        await db.commit()  # end any snapshot
        row = await db.execute(select(WebhookDelivery).where(WebhookDelivery.id == delivery_id))
        delivery = row.scalar_one()
        await db.refresh(delivery)
        return delivery


async def _endpoint(db, endpoint_id):
    with tenant_bypass("pytest: read endpoint"):
        row = await db.execute(select(WebhookEndpoint).where(WebhookEndpoint.id == endpoint_id))
        endpoint = row.scalar_one()
        await db.refresh(endpoint)
        return endpoint


# ---------------------------------------------------------------------------
# signature scheme
# ---------------------------------------------------------------------------


def test_signature_round_trip_and_rejections():
    secret = signing.generate_secret()
    assert secret.startswith("whsec_") and len(secret) > 40
    body = b'{"a":1}'
    header = signing.signature_header([secret], 1_000_000, body)
    assert header.startswith("t=1000000,v1=")
    assert signing.verify_signature(secret, header, body, now=1_000_100)
    assert not signing.verify_signature(secret, header, body + b" ", now=1_000_100)  # tampered
    assert not signing.verify_signature("whsec_other", header, body, now=1_000_100)  # wrong secret
    assert not signing.verify_signature(secret, header, body, now=1_000_000 + 301)  # replay window
    assert not signing.verify_signature(secret, "v1=abc", body)  # no timestamp
    # The documented formula, computed independently.
    import hashlib
    import hmac

    expected = hmac.new(secret.encode(), b"1000000." + body, hashlib.sha256).hexdigest()
    assert header == f"t=1000000,v1={expected}"


def test_secret_is_encrypted_at_rest():
    secret = signing.generate_secret()
    token = signing.encrypt_secret(secret)
    assert secret not in token
    assert signing.decrypt_secret(token) == secret
    with pytest.raises(signing.SecretDecryptionError):
        signing.decrypt_secret("not-a-token")


def test_backoff_doubles_and_caps():
    assert [service.backoff_seconds(n) for n in range(1, 9)] == [60, 120, 240, 480, 960, 1920, 3600, 3600]


# ---------------------------------------------------------------------------
# register -> emit_event -> worker delivers with a valid signature
# ---------------------------------------------------------------------------


async def test_emitted_event_is_delivered_signed(db_session, org_a, receiver):
    route = receiver.post(PINNED_URL).mock(return_value=httpx.Response(200, text="ok"))
    endpoint, secret = await _register(db_session, org_a, event_types=["book.*"])
    stored = await _endpoint(db_session, endpoint.id)
    assert secret not in stored.secret_encrypted  # never stored in clear

    event = await _emit(db_session, org_a.org_id, "book.created", {"book_id": "b-1", "title": "Dune"})
    created, due = await _fan_out_and_due(db_session)
    assert created == 1 and len(due) == 1

    outcome = await _attempt(db_session, due[0])
    assert outcome.attempted and outcome.success and outcome.status == DELIVERY_SUCCEEDED

    assert route.call_count == 1
    request = route.calls[0].request
    assert request.headers["host"] == RECEIVER_HOST  # pinned IP, original Host
    assert request.headers["x-spf-event-id"] == str(event.id)
    assert request.headers["x-spf-event-type"] == "book.created"
    assert request.headers["x-spf-delivery-attempt"] == "1"
    assert request.headers["content-type"] == "application/json"
    sig = request.headers["x-spf-signature"]
    assert sig.startswith(f"t={request.headers['x-spf-timestamp']},v1=")
    assert signing.verify_signature(secret, sig, request.content)
    body = json.loads(request.content)
    assert body["id"] == str(event.id)
    assert body["type"] == "book.created"
    assert body["org_id"] == str(org_a.org_id)
    assert body["data"] == {"book_id": "b-1", "title": "Dune"}

    delivery = await _delivery(db_session, due[0])
    assert delivery.status == DELIVERY_SUCCEEDED and delivery.last_status_code == 200
    attempts = await _attempts(db_session, delivery.id)
    assert [(a.attempt_number, a.status_code, a.success) for a in attempts] == [(1, 200, True)]
    assert attempts[0].latency_ms is not None and attempts[0].response_body == "ok"
    with tenant_bypass("pytest"):
        outbox = await db_session.get(PlatformEvent, event.id)
    assert outbox.dispatched_at is not None


async def test_fan_out_is_idempotent_and_respects_subscriptions(db_session, org_a, receiver):
    books, _ = await _register(db_session, org_a, event_types=["book.created"])
    chapters, _ = await _register(db_session, org_a, url="https://other.example.com/x", event_types=["chapter.*"])
    event = await _emit(db_session, org_a.org_id, "book.created")
    created, _ = await _fan_out_and_due(db_session)
    assert created == 1

    # A second sweep -- even one that sees the event as undispatched again
    # (two workers racing) -- must not queue it twice for the same endpoint.
    with tenant_bypass("pytest"):
        await db_session.execute(update(PlatformEvent).where(PlatformEvent.id == event.id).values(dispatched_at=None))
        await db_session.commit()
    created_again, _ = await _fan_out_and_due(db_session)
    assert created_again == 0
    with tenant_bypass("pytest"):
        rows = (await db_session.execute(select(WebhookDelivery))).scalars().all()
    assert [(r.endpoint_id, r.event_id) for r in rows] == [(books.id, event.id)]
    assert chapters.id not in {r.endpoint_id for r in rows}


async def test_inactive_endpoint_gets_nothing(db_session, org_a, receiver):
    endpoint, _ = await _register(db_session, org_a)
    with tenant_context(org_a.org_id):
        await service.update_endpoint(
            db_session, org_a.org_id, org_a.user_id, endpoint.id, EndpointUpdate(is_active=False)
        )
    await db_session.commit()
    await _emit(db_session, org_a.org_id)
    created, due = await _fan_out_and_due(db_session)
    assert created == 0 and due == []


async def test_endpoint_deactivated_after_queueing_cancels_delivery(db_session, org_a, receiver):
    route = receiver.post(PINNED_URL).mock(return_value=httpx.Response(200))
    endpoint, _ = await _register(db_session, org_a)
    await _emit(db_session, org_a.org_id)
    _, due = await _fan_out_and_due(db_session)
    with tenant_context(org_a.org_id):
        await service.update_endpoint(
            db_session, org_a.org_id, org_a.user_id, endpoint.id, EndpointUpdate(is_active=False)
        )
    await db_session.commit()
    outcome = await _attempt(db_session, due[0])
    assert not outcome.attempted and outcome.status == DELIVERY_CANCELLED
    assert route.call_count == 0


# ---------------------------------------------------------------------------
# retries, give-up, auto-disable
# ---------------------------------------------------------------------------


async def test_retries_with_backoff_on_500_then_succeeds(db_session, org_a, receiver):
    route = receiver.post(PINNED_URL).mock(
        side_effect=[httpx.Response(500, text="boom"), httpx.Response(503), httpx.Response(204)]
    )
    _, secret = await _register(db_session, org_a)
    event = await _emit(db_session, org_a.org_id)
    _, due = await _fan_out_and_due(db_session)
    delivery_id = due[0]

    first = await _attempt(db_session, delivery_id)
    assert first.attempted and not first.success and first.retry_in == 60
    delivery = await _delivery(db_session, delivery_id)
    assert delivery.status == DELIVERY_PENDING and delivery.attempt_count == 1
    wait = service._aware(delivery.next_attempt_at) - datetime.now(UTC)
    assert timedelta(seconds=50) < wait <= timedelta(seconds=61)

    # Not due yet: nothing is sent, nothing is logged.
    early = await _attempt(db_session, delivery_id)
    assert not early.attempted and route.call_count == 1

    await _make_due(db_session, delivery_id)
    second = await _attempt(db_session, delivery_id)
    assert not second.success and second.retry_in == 120

    await _make_due(db_session, delivery_id)
    third = await _attempt(db_session, delivery_id)
    assert third.success and third.status == DELIVERY_SUCCEEDED and third.retry_in is None

    attempts = await _attempts(db_session, delivery_id)
    assert [(a.attempt_number, a.status_code, a.success) for a in attempts] == [
        (1, 500, False),
        (2, 503, False),
        (3, 204, True),
    ]
    assert attempts[0].response_body == "boom" and attempts[0].error == "HTTP 500"
    # Same event id on every retry (receiver dedupe key); attempt numbers grow;
    # every attempt is freshly and validly signed.
    sent = [c.request for c in route.calls]
    assert {r.headers["x-spf-event-id"] for r in sent} == {str(event.id)}
    assert [r.headers["x-spf-delivery-attempt"] for r in sent] == ["1", "2", "3"]
    assert all(signing.verify_signature(secret, r.headers["x-spf-signature"], r.content) for r in sent)
    assert (await _endpoint(db_session, delivery.endpoint_id)).consecutive_failures == 0


async def test_gives_up_after_max_attempts_and_logs(db_session, org_a, receiver, monkeypatch, caplog):
    monkeypatch.setattr(get_settings(), "WEBHOOK_MAX_ATTEMPTS", 3)
    route = receiver.post(PINNED_URL).mock(return_value=httpx.Response(500))
    await _register(db_session, org_a)
    await _emit(db_session, org_a.org_id)
    _, due = await _fan_out_and_due(db_session)
    delivery_id = due[0]

    caplog.set_level(logging.WARNING, logger="app.modules.webhooks.service")
    outcomes = []
    for _ in range(3):
        outcomes.append(await _attempt(db_session, delivery_id))
        if outcomes[-1].status == DELIVERY_PENDING:
            await _make_due(db_session, delivery_id)
    assert [o.status for o in outcomes] == [DELIVERY_PENDING, DELIVERY_PENDING, DELIVERY_FAILED]
    assert outcomes[-1].retry_in is None

    after = await _attempt(db_session, delivery_id)
    assert not after.attempted and route.call_count == 3
    delivery = await _delivery(db_session, delivery_id)
    assert delivery.status == DELIVERY_FAILED and delivery.completed_at is not None and delivery.max_attempts == 3
    assert len(await _attempts(db_session, delivery_id)) == 3
    assert "gave up" in caplog.text


async def test_endpoint_disabled_after_20_consecutive_failures(db_session, org_a, receiver, monkeypatch):
    assert service.DISABLE_AFTER_CONSECUTIVE_FAILURES == 20
    monkeypatch.setattr(get_settings(), "WEBHOOK_MAX_ATTEMPTS", 1)
    route = receiver.post(PINNED_URL).mock(return_value=httpx.Response(500))
    endpoint, _ = await _register(db_session, org_a)
    for _ in range(21):
        await _emit(db_session, org_a.org_id)
    created, due = await _fan_out_and_due(db_session)
    assert created == 21

    for delivery_id in due[:19]:
        await _attempt(db_session, delivery_id)
    ep = await _endpoint(db_session, endpoint.id)
    assert ep.consecutive_failures == 19 and ep.is_active and ep.disabled_at is None

    await _attempt(db_session, due[19])
    ep = await _endpoint(db_session, endpoint.id)
    assert ep.consecutive_failures == 20
    assert not ep.is_active and ep.disabled_at is not None
    assert "20 consecutive" in ep.disabled_reason
    assert service.endpoint_status(ep) == "disabled"

    # The remaining queued delivery is cancelled, not sent.
    last = await _delivery(db_session, due[20])
    assert last.status == DELIVERY_CANCELLED
    assert (await _attempt(db_session, due[20])).attempted is False
    assert route.call_count == 20

    with tenant_bypass("pytest"):
        audit = (
            (await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "webhook.disabled")))
            .scalars()
            .all()
        )
    assert len(audit) == 1 and audit[0].target_id == str(endpoint.id)

    # Re-enabling resets the counter.
    with tenant_context(org_a.org_id):
        ep = await service.update_endpoint(
            db_session, org_a.org_id, org_a.user_id, endpoint.id, EndpointUpdate(is_active=True)
        )
    assert ep.consecutive_failures == 0 and ep.disabled_at is None and service.endpoint_status(ep) == "active"


async def test_a_success_resets_the_failure_counter(db_session, org_a, receiver, monkeypatch):
    monkeypatch.setattr(get_settings(), "WEBHOOK_MAX_ATTEMPTS", 1)
    receiver.post(PINNED_URL).mock(
        side_effect=[httpx.Response(500)] * 19 + [httpx.Response(200)] + [httpx.Response(500)]
    )
    endpoint, _ = await _register(db_session, org_a)
    for _ in range(21):
        await _emit(db_session, org_a.org_id)
    _, due = await _fan_out_and_due(db_session)
    for delivery_id in due:
        await _attempt(db_session, delivery_id)
    ep = await _endpoint(db_session, endpoint.id)
    assert ep.consecutive_failures == 1 and ep.is_active


# ---------------------------------------------------------------------------
# secret rotation overlap
# ---------------------------------------------------------------------------


async def test_secret_rotation_signs_with_both_secrets_during_overlap(db_session, org_a, receiver):
    route = receiver.post(PINNED_URL).mock(return_value=httpx.Response(200))
    endpoint, old_secret = await _register(db_session, org_a)
    with tenant_context(org_a.org_id):
        rotated, new_secret = await service.rotate_secret(db_session, org_a.org_id, org_a.user_id, endpoint.id, 24)
    await db_session.commit()
    assert new_secret != old_secret
    assert rotated.previous_secret_expires_at is not None

    await _emit(db_session, org_a.org_id)
    _, due = await _fan_out_and_due(db_session)
    await _attempt(db_session, due[0])
    req = route.calls[0].request
    header = req.headers["x-spf-signature"]
    assert header.count("v1=") == 2
    assert signing.verify_signature(new_secret, header, req.content)
    assert signing.verify_signature(old_secret, header, req.content)

    # Overlap over: only the new secret signs.
    with tenant_bypass("pytest: window ends"):
        await db_session.execute(
            update(WebhookEndpoint)
            .where(WebhookEndpoint.id == endpoint.id, WebhookEndpoint.org_id == org_a.org_id)
            .values(previous_secret_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db_session.commit()
    await _emit(db_session, org_a.org_id)
    _, due = await _fan_out_and_due(db_session)
    await _attempt(db_session, due[0])
    req = route.calls[1].request
    header = req.headers["x-spf-signature"]
    assert header.count("v1=") == 1
    assert signing.verify_signature(new_secret, header, req.content)
    assert not signing.verify_signature(old_secret, header, req.content)


async def test_rotation_without_overlap_revokes_old_secret_at_once(db_session, org_a, receiver):
    route = receiver.post(PINNED_URL).mock(return_value=httpx.Response(200))
    endpoint, old_secret = await _register(db_session, org_a)
    with tenant_context(org_a.org_id):
        _, new_secret = await service.rotate_secret(db_session, org_a.org_id, org_a.user_id, endpoint.id, 0)
    await db_session.commit()
    await _emit(db_session, org_a.org_id)
    _, due = await _fan_out_and_due(db_session)
    await _attempt(db_session, due[0])
    req = route.calls[0].request
    assert signing.verify_signature(new_secret, req.headers["x-spf-signature"], req.content)
    assert not signing.verify_signature(old_secret, req.headers["x-spf-signature"], req.content)


# ---------------------------------------------------------------------------
# SSRF
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/hook",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/hook",
        "http://10.0.0.1/hook",
        "https://metadata.example.com/hook",  # a name that resolves to the metadata address
        "https://internal.example.com/hook",
        "ftp://hooks.example.com/hook",
        "https://hooks.example.com:8443/hook",
        "https://user:pw@hooks.example.com/hook",
    ],
)
async def test_registration_refuses_unsafe_urls(db_session, org_a, dns, url):
    with tenant_context(org_a.org_id), pytest.raises(ValidationError) as exc:
        await service.create_endpoint(
            db_session, org_a.org_id, org_a.user_id, EndpointCreate(url=url, event_types=["*"])
        )
    assert "refused" in exc.value.message


async def test_update_refuses_unsafe_url(db_session, org_a, dns):
    endpoint, _ = await _register(db_session, org_a)
    with tenant_context(org_a.org_id), pytest.raises(ValidationError):
        await service.update_endpoint(
            db_session, org_a.org_id, org_a.user_id, endpoint.id, EndpointUpdate(url="http://169.254.169.254/")
        )


async def test_delivery_refuses_a_host_that_now_resolves_to_metadata(db_session, org_a, receiver, dns):
    route = receiver.post(PINNED_URL).mock(return_value=httpx.Response(200))
    await _register(db_session, org_a)
    await _emit(db_session, org_a.org_id)
    _, due = await _fan_out_and_due(db_session)

    dns[RECEIVER_HOST] = ["169.254.169.254"]  # DNS rebinding after registration
    outcome = await _attempt(db_session, due[0])
    assert outcome.attempted and not outcome.success
    assert route.call_count == 0
    attempts = await _attempts(db_session, due[0])
    assert "SSRF" in attempts[0].error and attempts[0].status_code is None


async def test_timeout_is_logged_as_failed_attempt(db_session, org_a, receiver):
    receiver.post(PINNED_URL).mock(side_effect=httpx.ConnectTimeout("slow"))
    await _register(db_session, org_a)
    await _emit(db_session, org_a.org_id)
    _, due = await _fan_out_and_due(db_session)
    outcome = await _attempt(db_session, due[0])
    assert not outcome.success and outcome.retry_in == 60
    attempts = await _attempts(db_session, due[0])
    assert attempts[0].error.startswith("timed out")


async def test_redirects_are_not_followed(db_session, org_a, receiver):
    route = receiver.post(PINNED_URL).mock(
        return_value=httpx.Response(302, headers={"location": "http://169.254.169.254/"})
    )
    await _register(db_session, org_a)
    await _emit(db_session, org_a.org_id)
    _, due = await _fan_out_and_due(db_session)
    outcome = await _attempt(db_session, due[0])
    assert not outcome.success and route.call_count == 1
    attempts = await _attempts(db_session, due[0])
    assert attempts[0].error.startswith("redirect not followed")


async def test_long_response_body_is_truncated_in_the_log(db_session, org_a, receiver):
    receiver.post(PINNED_URL).mock(return_value=httpx.Response(200, text="x" * 10_000))
    await _register(db_session, org_a)
    await _emit(db_session, org_a.org_id)
    _, due = await _fan_out_and_due(db_session)
    await _attempt(db_session, due[0])
    attempts = await _attempts(db_session, due[0])
    assert len(attempts[0].response_body) == service.RESPONSE_BODY_LIMIT


# ---------------------------------------------------------------------------
# two organizations
# ---------------------------------------------------------------------------


async def test_org_a_events_never_reach_org_b_endpoints(db_session, org_a, org_b, receiver):
    a_route = receiver.post(PINNED_URL).mock(return_value=httpx.Response(200))
    b_route = receiver.post("https://93.184.215.15/b").mock(return_value=httpx.Response(200))
    a_endpoint, _ = await _register(db_session, org_a)
    b_endpoint, _ = await _register(db_session, org_b, url="https://other.example.com/b")

    await _emit(db_session, org_a.org_id)
    created, due = await _fan_out_and_due(db_session)
    assert created == 1
    for delivery_id in due:
        await _attempt(db_session, delivery_id)
    assert a_route.call_count == 1 and b_route.call_count == 0
    with tenant_bypass("pytest"):
        rows = (await db_session.execute(select(WebhookDelivery))).scalars().all()
    assert {(r.org_id, r.endpoint_id) for r in rows} == {(org_a.org_id, a_endpoint.id)}


async def test_org_b_cannot_see_or_change_org_a_endpoints_or_deliveries(db_session, org_a, org_b, receiver):
    receiver.post(PINNED_URL).mock(return_value=httpx.Response(200))
    endpoint, _ = await _register(db_session, org_a)
    await _emit(db_session, org_a.org_id)
    _, due = await _fan_out_and_due(db_session)
    await _attempt(db_session, due[0])

    from app.core.exceptions import NotFoundError

    with tenant_context(org_b.org_id):
        assert await service.list_endpoints(db_session, org_b.org_id) == []
        # Even passing org A's id as the org, the guard filters to org B.
        assert await service.list_endpoints(db_session, org_a.org_id) == []
        for call in (
            service.get_endpoint(db_session, org_b.org_id, endpoint.id),
            service.update_endpoint(
                db_session, org_b.org_id, org_b.user_id, endpoint.id, EndpointUpdate(is_active=False)
            ),
            service.rotate_secret(db_session, org_b.org_id, org_b.user_id, endpoint.id),
            service.delete_endpoint(db_session, org_b.org_id, org_b.user_id, endpoint.id),
            service.send_test_event(db_session, org_b.org_id, org_b.user_id, endpoint.id),
            service.list_deliveries(db_session, org_b.org_id, endpoint.id),
            service.get_delivery(db_session, org_b.org_id, due[0]),
        ):
            with pytest.raises(NotFoundError):
                await call
    ep = await _endpoint(db_session, endpoint.id)
    assert ep.is_active


async def test_test_event_is_single_attempt_and_does_not_count_toward_disable(db_session, org_a, receiver):
    route = receiver.post(PINNED_URL).mock(return_value=httpx.Response(500))
    endpoint, secret = await _register(db_session, org_a, event_types=["book.created"])
    with tenant_context(org_a.org_id):
        delivery = await service.send_test_event(db_session, org_a.org_id, org_a.user_id, endpoint.id)
    await db_session.commit()
    assert route.call_count == 0  # queuing sends nothing
    outcome = await _attempt(db_session, delivery.id)
    assert outcome.attempted and outcome.status == DELIVERY_FAILED and outcome.retry_in is None
    req = route.calls[0].request
    assert req.headers["x-spf-event-type"] == "webhook.test"
    assert signing.verify_signature(secret, req.headers["x-spf-signature"], req.content)
    ep = await _endpoint(db_session, endpoint.id)
    assert ep.consecutive_failures == 0 and ep.last_response_code == 500
