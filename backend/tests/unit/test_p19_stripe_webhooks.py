"""P-19 / T-043 — Stripe webhooks: atomic dedupe, idempotent handlers, contract fixtures.

The payloads in ``tests/fixtures/stripe/`` are recorded-style Stripe events
(API version 2024-06-20 shapes: subscription created/updated/deleted, invoice
paid/payment_failed). Every delivery here is signed with a real Stripe
signature header and goes through ``stripe.Webhook.construct_event``, so the
fixtures must parse exactly as Stripe's library parses a live delivery.

On main these failed: the handlers wrote ``NOW()`` and ``:x::jsonb`` raw SQL,
joined a table that does not exist (``organization_members``), keyed their
audit rows by subscription/invoice id in the unique event-id column (so a
second event about the same subscription was dropped), and dedupe was
check-then-act.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
import stripe
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings
from app.core.security import hash_password
from app.database import Base
from app.models.organization import Organization
from app.models.user import User
from app.modules.billing import service
from app.modules.billing import webhook_handlers as wh
from app.modules.billing.models import BillingEvent
from app.modules.notifications.models import Notification
from app.schemas.common import PlanTier

# Q-01: these tables are tenant tables now; the module calls services and
# reads rows directly with explicit org ids, outside any request.
pytestmark = pytest.mark.usefixtures("tenant_bypass")


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "stripe"
SECRET = "whsec_p19_contract_test_secret"
CUSTOMER = "cus_P19ContractTest"
WEBHOOK = f"{get_settings().API_V1_PREFIX}/billing/webhook"
FIXTURE_NAMES = [
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
    "invoice.paid",
    "invoice.payment_failed",
]


@pytest.fixture(autouse=True)
def _stripe_test_mode(monkeypatch):
    monkeypatch.setattr(service.settings, "STRIPE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(service, "_stripe_configured", True)


def _payload(name: str, org_id: uuid.UUID, *, event_id: str | None = None) -> bytes:
    raw = (FIXTURES / f"{name}.json").read_text(encoding="utf-8")
    raw = raw.replace("{{ORG_ID}}", str(org_id)).replace("{{CUSTOMER_ID}}", CUSTOMER)
    if event_id is not None:
        data = json.loads(raw)
        data["id"] = event_id
        raw = json.dumps(data)
    return raw.encode()


def _sign(payload: bytes, secret: str = SECRET) -> str:
    ts = int(time.time())
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


async def _deliver(client, payload: bytes):
    return await client.post(WEBHOOK, content=payload, headers={"stripe-signature": _sign(payload)})


async def _link_customer(db, org_id: uuid.UUID, **values) -> None:
    await db.execute(
        update(Organization).where(Organization.id == org_id).values(stripe_customer_id=CUSTOMER, **values)
    )
    await db.commit()


async def _org(db, org_id: uuid.UUID) -> Organization:
    db.expire_all()
    return (await db.execute(select(Organization).where(Organization.id == org_id))).scalar_one()


async def _events(db, org_id: uuid.UUID | None = None) -> list[BillingEvent]:
    query = select(BillingEvent).order_by(BillingEvent.created_at)
    if org_id is not None:
        query = query.where(BillingEvent.org_id == org_id)
    return list((await db.execute(query)).scalars().all())


async def _notifications(db, org_id: uuid.UUID) -> int:
    return int(await db.scalar(select(func.count()).select_from(Notification).where(Notification.org_id == org_id)))


def _tier(org: Organization) -> str:
    return str(getattr(org.plan_tier, "value", org.plan_tier))


def _status(org: Organization) -> str:
    return str(getattr(org.subscription_status, "value", org.subscription_status))


# ---------------------------------------------------------------------------
# Contract: the fixtures parse like live deliveries
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_fixture_parses_with_a_real_stripe_signature(name):
    org_id = uuid.uuid4()
    payload = _payload(name, org_id)
    event = stripe.Webhook.construct_event(payload, _sign(payload), SECRET)
    assert event["type"] == name
    assert event["id"].startswith("evt_")
    obj = event["data"]["object"]
    assert obj["customer"] == CUSTOMER
    if name.startswith("customer.subscription."):
        assert obj["object"] == "subscription"
        assert obj["metadata"]["org_id"] == str(org_id)
        assert PlanTier(obj["metadata"]["plan_tier"])
    else:
        assert obj["object"] == "invoice"
        assert obj["id"].startswith("in_")


@pytest.mark.asyncio
async def test_a_tampered_payload_is_refused(client, db_session, org_a):
    await _link_customer(db_session, org_a.org_id)
    payload = _payload("invoice.paid", org_a.org_id)
    sig = _sign(payload)
    resp = await client.post(WEBHOOK, content=payload.replace(b"7900", b"1"), headers={"stripe-signature": sig})
    assert resp.status_code == 400
    assert await _events(db_session) == []
    # The untampered delivery with the same signature is accepted.
    assert (await client.post(WEBHOOK, content=payload, headers={"stripe-signature": sig})).status_code == 200


# ---------------------------------------------------------------------------
# Handlers through the endpoint
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_subscription_lifecycle_from_fixtures(client, db_session, org_a):
    await _link_customer(db_session, org_a.org_id)

    created = await _deliver(client, _payload("customer.subscription.created", org_a.org_id))
    assert created.json()["status"] == "processed", created.text
    org = await _org(db_session, org_a.org_id)
    assert (_tier(org), _status(org)) == ("pro", "active")
    assert org.stripe_subscription_id == "sub_1QZx8mLkdIwHu7ixAbCdEfGh"

    updated = await _deliver(client, _payload("customer.subscription.updated", org_a.org_id))
    assert updated.json()["status"] == "processed", updated.text
    assert _tier(await _org(db_session, org_a.org_id)) == "business"

    deleted = await _deliver(client, _payload("customer.subscription.deleted", org_a.org_id))
    assert deleted.json()["status"] == "processed", deleted.text
    org = await _org(db_session, org_a.org_id)
    assert (_tier(org), _status(org)) == ("free", "canceled")

    # One row per Stripe event — the second and third events about the same
    # subscription are not swallowed by a subscription-id key.
    events = await _events(db_session, org_a.org_id)
    assert sorted(e.event_type for e in events) == [
        "subscription_canceled",
        "subscription_upgraded",
        "subscription_upgraded",
    ]
    assert len({e.stripe_event_id for e in events}) == 3
    assert all(e.stripe_event_id.startswith("evt_") for e in events)
    # The owner was notified of each change (owner lookup reads `users`).
    assert await _notifications(db_session, org_a.org_id) == 3


@pytest.mark.asyncio
async def test_invoice_paid_fixture_reactivates(client, db_session, org_a):
    await _link_customer(db_session, org_a.org_id, subscription_status="past_due", plan_tier="pro")
    resp = await _deliver(client, _payload("invoice.paid", org_a.org_id))
    assert resp.json()["status"] == "processed", resp.text
    assert _status(await _org(db_session, org_a.org_id)) == "active"
    (event,) = await _events(db_session, org_a.org_id)
    assert event.event_type == "invoice_paid"
    assert event.event_data["invoice_id"] == "in_1QZx8mLkdIwHu7ixZ1x2C3v4"


@pytest.mark.asyncio
async def test_repeated_failures_of_one_invoice_are_counted(client, db_session, org_a):
    """Three failure events for one invoice: attempts 1, 2, 3, then downgrade.

    On main every failure after the first was dropped (its audit row used the
    invoice id as the unique event id), so the counter never passed 2."""
    await _link_customer(db_session, org_a.org_id, plan_tier="pro", subscription_status="active")
    for n in (1, 2, 3):
        payload = _payload("invoice.payment_failed", org_a.org_id, event_id=f"evt_p19_fail_{n}")
        resp = await _deliver(client, payload)
        assert resp.json()["status"] == "processed", resp.text
        org = await _org(db_session, org_a.org_id)
        if n < 3:
            assert (_tier(org), _status(org)) == ("pro", "past_due")
    org = await _org(db_session, org_a.org_id)
    assert (_tier(org), _status(org)) == ("free", "unpaid")
    attempts = sorted(e.event_data["attempt_count"] for e in await _events(db_session, org_a.org_id))
    assert attempts == [1, 2, 3]


@pytest.mark.asyncio
async def test_unresolvable_customer_is_recorded_not_applied(client, db_session, org_a):
    resp = await _deliver(client, _payload("invoice.paid", org_a.org_id))  # customer not linked
    assert resp.json()["status"] == "processed"
    (event,) = await _events(db_session)
    assert event.event_type == "unresolved"
    assert event.org_id == wh.UNRESOLVED_ORG_ID


# ---------------------------------------------------------------------------
# Dedupe
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_redelivered_event_is_processed_once(client, db_session, org_a):
    await _link_customer(db_session, org_a.org_id)
    payload = _payload("customer.subscription.created", org_a.org_id)
    first = await _deliver(client, payload)
    second = await _deliver(client, payload)
    assert first.json()["status"] == "processed"
    assert second.json()["status"] == "duplicate"
    assert len(await _events(db_session, org_a.org_id)) == 1
    assert await _notifications(db_session, org_a.org_id) == 1


@pytest_asyncio.fixture
async def race_db(tmp_path):
    """A file-backed SQLite database: two connections, real write locking.

    The suite's in-memory engine shares one connection between sessions, so
    it cannot show two transactions racing. Here a second writer blocks on
    the first until it commits — the same shape as Postgres blocking on the
    unique index.
    """
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'race.db'}", connect_args={"timeout": 30})
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    org_id = uuid.uuid4()
    async with maker() as s:
        s.add(Organization(id=org_id, name="Race Org", slug=f"race-{org_id.hex[:8]}", stripe_customer_id=CUSTOMER))
        await s.flush()
        s.add(
            User(
                org_id=org_id,
                email="owner@race.test",
                password_hash=hash_password("not-a-real-password"),
                name="Race Owner",
                role="owner",
                is_active=True,
            )
        )
        await s.commit()
    yield maker, org_id
    await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_duplicate_delivery_is_processed_once(race_db):
    """Two deliveries of one event racing in two transactions: one processes it."""
    maker, org_id = race_db
    payload = _payload("customer.subscription.created", org_id)

    async def deliver() -> str:
        async with maker() as db:
            result = await service.handle_webhook_event(db, payload, _sign(payload))
            return result["status"]

    statuses = await asyncio.gather(deliver(), deliver())
    assert sorted(statuses) == ["duplicate", "processed"]

    async with maker() as db:
        rows = list((await db.execute(select(BillingEvent))).scalars().all())
        assert len(rows) == 1
        assert rows[0].event_type == "subscription_upgraded"
        assert rows[0].org_id == org_id
        assert await _notifications(db, org_id) == 1
        org = (await db.execute(select(Organization).where(Organization.id == org_id))).scalar_one()
        assert _tier(org) == "pro"


@pytest.mark.asyncio
async def test_claim_is_atomic_and_released_by_rollback(db_session):
    assert await wh.claim_event(db_session, "evt_p19_claim", "invoice.paid") is True
    assert await wh.claim_event(db_session, "evt_p19_claim", "invoice.paid") is False
    await db_session.rollback()  # the handler failed: Stripe's retry must be able to reclaim
    assert await wh.claim_event(db_session, "evt_p19_claim", "invoice.paid") is True
    assert await wh.is_event_processed(db_session, "evt_p19_claim") is True


# ---------------------------------------------------------------------------
# Each handler is idempotent on the Stripe event id
# ---------------------------------------------------------------------------


def _subscription(org_id: uuid.UUID, tier: str = "pro") -> dict:
    data = json.loads(_payload("customer.subscription.created", org_id))["data"]["object"]
    data["metadata"]["plan_tier"] = tier
    return data


def _invoice(org_id: uuid.UUID) -> dict:
    return json.loads(_payload("invoice.payment_failed", org_id))["data"]["object"]


HANDLER_CASES = {
    "upgrade": lambda db, org, eid: wh.handle_subscription_upgrade(
        db, org, _subscription(org, "pro"), PlanTier.FREE, PlanTier.PRO, event_id=eid
    ),
    "downgrade": lambda db, org, eid: wh.handle_subscription_downgrade(
        db, org, _subscription(org, "starter"), PlanTier.PRO, PlanTier.STARTER, event_id=eid
    ),
    "payment_failure": lambda db, org, eid: wh.handle_payment_failure(db, org, _invoice(org), 1, event_id=eid),
    "canceled": lambda db, org, eid: wh.handle_subscription_canceled(db, org, _subscription(org), event_id=eid),
    "trial_will_end": lambda db, org, eid: wh.handle_trial_will_end(db, org, _subscription(org), 3, event_id=eid),
    "invoice_paid": lambda db, org, eid: wh.handle_invoice_paid(db, org, _invoice(org), event_id=eid),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", sorted(HANDLER_CASES))
async def test_each_handler_is_idempotent(db_session, org_a, case):
    event_id = f"evt_p19_idem_{case}"
    await HANDLER_CASES[case](db_session, org_a.org_id, event_id)
    await db_session.commit()
    org = await _org(db_session, org_a.org_id)
    state = (_tier(org), _status(org), org.stripe_subscription_id)
    notified = await _notifications(db_session, org_a.org_id)

    await HANDLER_CASES[case](db_session, org_a.org_id, event_id)  # redelivery
    await db_session.commit()

    org = await _org(db_session, org_a.org_id)
    assert (_tier(org), _status(org), org.stripe_subscription_id) == state
    # invoice.paid notifies nobody; every other handler notifies the owner once.
    assert await _notifications(db_session, org_a.org_id) == notified == (0 if case == "invoice_paid" else 1)
    rows = [e for e in await _events(db_session) if e.stripe_event_id == event_id]
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_payment_attempts_are_counted_per_org(db_session, org_a, org_b):
    """Org B's failures on an invoice id never count toward org A's attempts."""
    invoice = _invoice(org_a.org_id)
    await wh.handle_payment_failure(db_session, org_b.org_id, invoice, 1, event_id="evt_p19_b_1")
    await wh.handle_payment_failure(db_session, org_b.org_id, invoice, 2, event_id="evt_p19_b_2")
    await db_session.commit()
    assert await wh.get_payment_attempt_count(db_session, org_a.org_id, invoice["id"]) == 1
    assert await wh.get_payment_attempt_count(db_session, org_b.org_id, invoice["id"]) == 3


@pytest.mark.asyncio
async def test_owner_lookup_reads_users(db_session, org_a, org_b):
    assert await wh._get_org_owner(db_session, org_a.org_id) == (org_a.user_id, org_a.user.email)
    assert await wh._get_org_owner(db_session, uuid.uuid4()) == (None, None)
