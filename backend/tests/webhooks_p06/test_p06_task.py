"""P-06: the ``webhooks.deliver`` Celery task, run for real (eager mode).

The task opens its own sessions (``app.database.async_session``) on a fresh
event loop, as in a worker. These tests point it at a file-backed SQLite
database so the seed (written on another loop) and the task see the same
data. Fails on main: ``app.tasks.webhooks`` does not exist there.
"""

from __future__ import annotations

import asyncio
import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.events import emit_event
from app.core.tenant import tenant_bypass
from app.database import Base
from app.modules.webhooks import service, signing
from app.modules.webhooks.models import DELIVERY_SUCCEEDED, WebhookDelivery, WebhookEndpoint
from tests.webhooks_p06.conftest import PINNED_URL, RECEIVER_URL


@pytest.fixture
def task_db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'p06.db'}", poolclass=NullPool)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _create():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_create())
    monkeypatch.setattr("app.tasks.webhooks.async_session", factory)
    yield factory
    asyncio.run(engine.dispose())


def _seed(factory) -> tuple[uuid.UUID, str, uuid.UUID]:
    from app.models.organization import Organization

    async def _go():
        async with factory() as db:
            org = Organization(id=uuid.uuid4(), name="Task Org", slug=f"task-{uuid.uuid4().hex[:8]}")
            db.add(org)
            secret = signing.generate_secret()
            endpoint = WebhookEndpoint(
                id=uuid.uuid4(),
                org_id=org.id,
                url=RECEIVER_URL,
                event_types=["book.created"],
                is_active=True,
                secret_encrypted=signing.encrypt_secret(secret),
                consecutive_failures=0,
            )
            db.add(endpoint)
            await db.flush()
            event = await emit_event(db, org.id, "book.created", {"book_id": "b-9"})
            await db.commit()
            return endpoint.id, secret, event.id

    return asyncio.run(_go())


def _deliveries(factory) -> list[WebhookDelivery]:
    async def _go():
        async with factory() as db:
            with tenant_bypass("pytest: read"):
                return list((await db.execute(select(WebhookDelivery))).scalars().all())

    return asyncio.run(_go())


def test_task_is_registered_under_the_contract_name_and_scheduled():
    import app.tasks.webhooks  # noqa: F401  # a worker imports it via ``include``
    from app.tasks import celery_app
    from app.tasks.config import platform_beat_schedule

    assert "app.tasks.webhooks" in celery_app.conf.include
    assert "webhooks.deliver" in celery_app.tasks
    assert platform_beat_schedule()["webhooks-deliver-sweep"]["task"] == "webhooks.deliver"


def test_beat_sweep_fans_out_and_delivers_signed(task_db, receiver, celery_eager):
    from app.tasks.webhooks import deliver

    route = receiver.post(PINNED_URL).mock(return_value=httpx.Response(200))
    endpoint_id, secret, event_id = _seed(task_db)

    result = deliver.delay().get()  # what beat runs every 60 s
    assert result["mode"] == "sweep" and result["deliveries_created"] == 1 and result["enqueued"] == 1

    assert route.call_count == 1
    request = route.calls[0].request
    assert request.headers["x-spf-event-id"] == str(event_id)
    assert signing.verify_signature(secret, request.headers["x-spf-signature"], request.content)
    [delivery] = _deliveries(task_db)
    assert delivery.endpoint_id == endpoint_id and delivery.status == DELIVERY_SUCCEEDED

    # A second sweep finds nothing new and sends nothing.
    again = deliver.delay().get()
    assert again["deliveries_created"] == 0 and again["enqueued"] == 0 and route.call_count == 1


def test_failed_attempt_reschedules_itself_with_backoff(task_db, receiver, celery_eager, monkeypatch):
    from app.tasks.webhooks import deliver

    route = receiver.post(PINNED_URL).mock(return_value=httpx.Response(500))
    _seed(task_db)

    # Fan out without delivering, then run one delivery task by id.
    async def _fan():
        async with task_db() as db:
            with tenant_bypass("pytest: fan out"):
                await service.fan_out(db)
                await db.commit()

    asyncio.run(_fan())
    [delivery] = _deliveries(task_db)

    scheduled: list[dict] = []
    monkeypatch.setattr(deliver, "apply_async", lambda *a, **kw: scheduled.append(kw))
    # .run() skips Celery's prerun signal, so enter the bypass a worker would.
    with tenant_bypass("pytest: worker"):
        result = deliver.run(delivery_id=str(delivery.id), org_id=str(delivery.org_id))
    assert result["attempted"] is True and result["status"] == "pending" and result["retry_in"] == 60
    assert scheduled == [{"kwargs": {"delivery_id": str(delivery.id), "org_id": str(delivery.org_id)}, "countdown": 60}]
    assert route.call_count == 1

    # The duplicate/early message is a no-op: the attempt is not due yet.
    with tenant_bypass("pytest: worker"):
        again = deliver.run(delivery_id=str(delivery.id), org_id=str(delivery.org_id))
    assert again["attempted"] is False and route.call_count == 1
