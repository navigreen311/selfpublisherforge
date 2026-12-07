"""P-23: by-id task lookups are confined to the task's org (two-org negatives).

Each test seeds a row in org A, then runs the real Celery task (through the
eager tracer, in a worker thread like a worker would) with org B's id and A's
row id: the forged pair must find nothing and change nothing. Where useful the
same call with org A is shown to work, so "nothing" is not just a broken task.

Fails on main: the tasks take no ``org_id`` (TypeError / unexpected keyword)
or ignore it, and every task runs inside a blanket bypass, so the row is
found and acted on whatever org the message names.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app.core.tenant import tenant_bypass
from app.tasks.reliability import InMemoryRedis, MissingOrgIdError, set_task_redis
from tests.conftest import TestingSessionLocal

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _fresh_task_state():
    previous = set_task_redis(InMemoryRedis())
    yield
    set_task_redis(previous)


async def _run(task: Any, *args: Any, **kwargs: Any) -> Any:
    """Run ``task`` through Celery's eager tracer in a thread (no running loop there)."""
    return await asyncio.to_thread(lambda: task.apply(args=args, kwargs=kwargs, throw=True).get())


async def _refetch(db, model, row_id):
    with tenant_bypass("pytest: read back"):
        db.expire_all()
        return (await db.execute(select(model).where(model.id == row_id))).scalar_one()


# ---------------------------------------------------------------------------
# Agent tasks (AgentTask / AgentWorkflow are not TenantModels: explicit filter)
# ---------------------------------------------------------------------------


async def _agent_rows(db, org_id, user_id):
    from app.modules.agent_system.models import (
        Agent,
        AgentBudget,
        AgentTask,
        AgentType,
        AgentWorkflow,
        PermissionLevel,
        TaskStatus,
        WorkflowStatus,
    )

    agent = Agent(
        org_id=org_id,
        agent_type=AgentType.RESEARCH,
        name="P-23 agent",
        permission_level=PermissionLevel.AUTO_EXECUTE_LOW,
        model_id="test-model",
        max_tokens=100,
        temperature=0.5,
        is_enabled=True,
        config={},
    )
    db.add(agent)
    await db.flush()
    db.add(AgentBudget(org_id=org_id, agent_id=agent.id, daily_token_limit=10**9, daily_usd_limit=10**6))
    task = AgentTask(
        org_id=org_id,
        agent_id=agent.id,
        title="Research",
        status=TaskStatus.PENDING,
        created_by=user_id,
        input_data={"instructions": "go"},
    )
    workflow = AgentWorkflow(
        org_id=org_id, name="Flow", status=WorkflowStatus.DRAFT, steps=[], created_by=user_id, context={}
    )
    db.add_all([task, workflow])
    await db.commit()
    return task.id, workflow.id


async def test_agent_task_of_another_org_is_not_found(db_session, org_a, org_b, monkeypatch):
    from app.modules.agent_system import executor as executor_module
    from app.modules.agent_system.models import AgentTask, TaskStatus
    from app.tasks import agent_system as agent_tasks

    monkeypatch.setattr(agent_tasks, "async_session", TestingSessionLocal)

    async def _must_not_execute(*_a, **_k):
        raise AssertionError("executed a task of another org")

    monkeypatch.setattr(executor_module.TaskExecutor, "execute", _must_not_execute)
    org_a_id, org_b_id, user_a = org_a.org_id, org_b.org_id, org_a.user_id
    task_id, _ = await _agent_rows(db_session, org_a_id, user_a)

    out = await _run(agent_tasks.execute_agent_task, str(task_id), "writer", org_id=str(org_b_id))
    assert out["status"] == "not_found"
    assert (await _refetch(db_session, AgentTask, task_id)).status == TaskStatus.PENDING


async def test_agent_task_without_org_is_refused(db_session, org_a):
    from app.tasks import agent_system as agent_tasks

    task_id, _ = await _agent_rows(db_session, org_a.org_id, org_a.user_id)
    with pytest.raises(MissingOrgIdError):
        await _run(agent_tasks.execute_agent_task, str(task_id), "writer")


async def test_agent_workflow_of_another_org_is_not_found(db_session, org_a, org_b, monkeypatch):
    from app.modules.agent_system import workflow_engine
    from app.modules.agent_system.models import AgentWorkflow, WorkflowStatus
    from app.tasks import agent_system as agent_tasks

    monkeypatch.setattr(agent_tasks, "async_session", TestingSessionLocal)

    async def _must_not_start(*_a, **_k):
        raise AssertionError("started a workflow of another org")

    monkeypatch.setattr(workflow_engine.WorkflowEngine, "start_workflow", _must_not_start)
    org_b_id = org_b.org_id
    _, workflow_id = await _agent_rows(db_session, org_a.org_id, org_a.user_id)

    out = await _run(agent_tasks.execute_agent_workflow, str(workflow_id), "writer", org_id=str(org_b_id))
    assert out["status"] == "not_found"
    assert (await _refetch(db_session, AgentWorkflow, workflow_id)).status == WorkflowStatus.DRAFT


# ---------------------------------------------------------------------------
# Analytics report
# ---------------------------------------------------------------------------


async def test_report_of_another_org_is_not_generated(db_session, org_a, org_b, monkeypatch):
    from app.modules.analytics import report_builder
    from app.modules.analytics.models import Report
    from app.tasks import analytics as analytics_tasks

    monkeypatch.setattr(analytics_tasks, "async_session", TestingSessionLocal)
    generated: list[Any] = []

    async def fake_generate(db, report):
        generated.append(report.id)
        report.status = "completed"
        return report

    monkeypatch.setattr(report_builder, "generate_report", fake_generate)
    org_a_id, org_b_id = org_a.org_id, org_b.org_id
    report = Report(org_id=org_a_id, title="Q3", report_type="sales", status="pending", output_format="pdf")
    db_session.add(report)
    await db_session.commit()

    out = await _run(analytics_tasks.scheduled_report_generation, str(report.id), org_id=str(org_b_id))
    assert "not found" in out["error"]
    assert generated == []

    out = await _run(analytics_tasks.scheduled_report_generation, str(report.id), org_id=str(org_a_id))
    assert out["status"] == "completed" and generated == [report.id]


# ---------------------------------------------------------------------------
# Audiobook mastering
# ---------------------------------------------------------------------------


async def _audiobook(db, org_id):
    from app.models.audiobook import AudiobookChapter, AudiobookGenerationJob, AudiobookProject
    from app.models.project import Book, Project, ProjectType

    project = Project(id=uuid.uuid4(), org_id=org_id, title="P", type=ProjectType.BOOK)
    db.add(project)
    await db.flush()
    book = Book(id=uuid.uuid4(), project_id=project.id, title="B")
    db.add(book)
    await db.flush()
    ab = AudiobookProject(id=uuid.uuid4(), org_id=org_id, book_id=book.id, title="AB")
    db.add(ab)
    await db.flush()
    db.add(
        AudiobookChapter(
            id=uuid.uuid4(),
            audiobook_project_id=ab.id,
            chapter_number=1,
            source_text="Hi.",
            status="approved",
            audio_url="s3://bucket/ch1.wav",
        )
    )
    job = AudiobookGenerationJob(
        id=uuid.uuid4(), audiobook_project_id=ab.id, job_type="master_merge", status="queued", input_params={}
    )
    db.add(job)
    await db.commit()
    return ab.id, job.id


async def test_mastering_of_another_orgs_project_does_nothing(db_session, org_a, org_b, monkeypatch):
    import app.database
    from app.models.audiobook import AudiobookGenerationJob
    from app.tasks import mastering_tasks

    monkeypatch.setattr(app.database, "async_session", TestingSessionLocal)
    monkeypatch.setattr(mastering_tasks, "_publish_event", lambda *a, **k: None)
    org_b_id = org_b.org_id
    project_id, job_id = await _audiobook(db_session, org_a.org_id)

    out = await _run(mastering_tasks.master_audiobook_task, str(job_id), str(project_id), org_id=str(org_b_id))
    assert out == {"status": "not_found"}
    assert (await _refetch(db_session, AudiobookGenerationJob, job_id)).status == "queued"

    out = await _run(mastering_tasks.validate_audiobook_task, str(project_id), org_id=str(org_b_id))
    assert out == {"status": "not_found"}


# ---------------------------------------------------------------------------
# Publishing listing sync
# ---------------------------------------------------------------------------


async def test_listing_of_another_org_is_not_synced(db_session, org_a, org_b, monkeypatch):
    from app.models.project import Book, Project, ProjectType
    from app.models.publishing import (
        Listing,
        ListingStatus,
        PublishingAccount,
        PublishingAccountStatus,
        PublishingPlatform,
    )
    from app.tasks import publishing_ops

    monkeypatch.setattr(publishing_ops, "_session_factory", lambda: TestingSessionLocal)
    org_a_id, org_b_id = org_a.org_id, org_b.org_id
    project = Project(id=uuid.uuid4(), org_id=org_a_id, title="P", type=ProjectType.BOOK)
    db_session.add(project)
    await db_session.flush()
    book = Book(id=uuid.uuid4(), project_id=project.id, title="B")
    account = PublishingAccount(
        id=uuid.uuid4(),
        org_id=org_a_id,
        platform=PublishingPlatform.KDP,
        credentials_encrypted="KDP",
        status=PublishingAccountStatus.ACTIVE,
    )
    db_session.add_all([book, account])
    await db_session.flush()
    listing = Listing(
        id=uuid.uuid4(),
        book_id=book.id,
        publishing_account_id=account.id,
        status=ListingStatus.DRAFT,
        listing_data={"platform": "kdp"},
    )
    db_session.add(listing)
    await db_session.commit()

    out = await _run(publishing_ops.task_sync_listing, str(listing.id), "kdp", org_id=str(org_b_id))
    assert out["status"] == "not_found"
    row = await _refetch(db_session, Listing, listing.id)
    assert row.status == ListingStatus.DRAFT and "last_sync_status" not in (row.listing_data or {})


# ---------------------------------------------------------------------------
# Privacy export / erase
# ---------------------------------------------------------------------------


async def _privacy_request(db, org_id, user_id, kind, status, **extra):
    from app.modules.privacy.models import PrivacyRequest

    req = PrivacyRequest(id=uuid.uuid4(), org_id=org_id, user_id=user_id, kind=kind, status=status, **extra)
    db.add(req)
    await db.commit()
    return req.id


@pytest.fixture
def privacy_sessions(monkeypatch):
    from app.tasks import privacy as privacy_tasks

    async def _no_dispose() -> None:
        return None

    monkeypatch.setattr(privacy_tasks, "async_session", TestingSessionLocal)
    monkeypatch.setattr(privacy_tasks, "_dispose_engine", _no_dispose)
    return privacy_tasks


async def test_privacy_export_of_another_org_is_missing(db_session, org_a, org_b, privacy_sessions):
    from app.modules.privacy.models import PrivacyRequest

    org_b_id = org_b.org_id
    rid = await _privacy_request(db_session, org_a.org_id, org_a.user_id, "export", "pending")

    out = await _run(privacy_sessions.export_user_data, str(rid), org_id=str(org_b_id))
    assert out == {"request_id": str(rid), "status": "missing"}
    assert (await _refetch(db_session, PrivacyRequest, rid)).status == "pending"


async def test_privacy_erase_of_another_org_is_missing(db_session, org_a, org_b, privacy_sessions):
    from app.models.user import User
    from app.modules.privacy.models import PrivacyRequest

    org_b_id, user_a = org_b.org_id, org_a.user_id
    rid = await _privacy_request(
        db_session,
        org_a.org_id,
        user_a,
        "erasure",
        "scheduled",
        scheduled_for=datetime.now(UTC) - timedelta(days=1),
    )

    out = await _run(privacy_sessions.erase_user, str(rid), org_id=str(org_b_id))
    assert out == {"results": {str(rid): "missing"}}
    assert (await _refetch(db_session, PrivacyRequest, rid)).status == "scheduled"
    assert (await _refetch(db_session, User, user_a)).deleted_at is None

    with pytest.raises(MissingOrgIdError):
        await _run(privacy_sessions.erase_user, str(rid))


async def test_expired_exports_sweep_expires_only_due_bundles(db_session, org_a, org_b, privacy_sessions, monkeypatch):
    from app.modules.privacy import storage
    from app.modules.privacy.models import PrivacyRequest

    deleted: list[str] = []

    class _Store:
        def delete(self, key: str) -> None:
            deleted.append(key)

    monkeypatch.setattr(storage, "get_export_store", lambda: _Store())
    now = datetime.now(UTC)
    old = await _privacy_request(
        db_session,
        org_a.org_id,
        org_a.user_id,
        "export",
        "ready",
        expires_at=now - timedelta(hours=1),
        storage_key="k1",
    )
    fresh = await _privacy_request(
        db_session,
        org_b.org_id,
        org_b.user_id,
        "export",
        "ready",
        expires_at=now + timedelta(hours=5),
        storage_key="k2",
    )

    out = await _run(privacy_sessions.expire_exports)
    assert out == {"expired": 1}
    assert deleted == ["k1"]
    assert (await _refetch(db_session, PrivacyRequest, old)).status == "expired"
    assert (await _refetch(db_session, PrivacyRequest, fresh)).status == "ready"


# ---------------------------------------------------------------------------
# Webhook delivery
# ---------------------------------------------------------------------------


async def test_webhook_delivery_of_another_org_is_missing(db_session, org_a, org_b, monkeypatch):
    from app.modules.webhooks.models import WebhookDelivery
    from app.tasks import webhooks as webhook_tasks

    monkeypatch.setattr(webhook_tasks, "async_session", TestingSessionLocal)
    org_b_id = org_b.org_id
    delivery = WebhookDelivery(
        id=uuid.uuid4(),
        org_id=org_a.org_id,
        endpoint_id=uuid.uuid4(),
        event_id=uuid.uuid4(),
        event_type="book.created",
        payload={"x": 1},
        status="pending",
        attempt_count=0,
        max_attempts=5,
        next_attempt_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    db_session.add(delivery)
    await db_session.commit()

    out = await _run(webhook_tasks.deliver, delivery_id=str(delivery.id), org_id=str(org_b_id))
    assert out["status"] == "missing" and out["attempted"] is False
    assert (await _refetch(db_session, WebhookDelivery, delivery.id)).attempt_count == 0

    with pytest.raises(MissingOrgIdError):
        await _run(webhook_tasks.deliver, delivery_id=str(delivery.id))


# ---------------------------------------------------------------------------
# Proof-order poll
# ---------------------------------------------------------------------------


async def test_proof_order_poll_of_another_org_polls_nothing(db_session, org_a, org_b, monkeypatch):
    from app.modules.proof_orders import service as proof_service
    from app.modules.proof_orders.models import ProofOrder
    from app.modules.proof_orders.vendors import VendorError
    from app.tasks import proof_orders as proof_tasks

    asked: list[str] = []

    class _Vendor:
        name = "fakevendor"

        async def get_status(self, vendor_order_id: str):
            asked.append(vendor_order_id)
            raise VendorError("stop here")

    monkeypatch.setattr(proof_tasks, "async_session", TestingSessionLocal)
    monkeypatch.setattr(proof_service, "get_vendor", lambda: _Vendor())
    org_a_id, org_b_id = org_a.org_id, org_b.org_id
    order = ProofOrder(
        id=uuid.uuid4(),
        org_id=org_a_id,
        book_id=uuid.uuid4(),
        vendor="fakevendor",
        status="submitted",
        quantity=1,
        shipping_level="MAIL",
        page_count=120,
        interior_url="https://files.example.com/i.pdf",
        cover_url="https://files.example.com/c.pdf",
        shipping_address={"name": "A"},
        vendor_order_id="V-1",
    )
    db_session.add(order)
    await db_session.commit()

    out = await _run(proof_tasks.poll_proof_orders, order_id=str(order.id), org_id=str(org_b_id))
    assert out["polled"] == 0 and asked == []

    out = await _run(proof_tasks.poll_proof_orders, order_id=str(order.id), org_id=str(org_a_id))
    assert out["polled"] == 1 and asked == ["V-1"]


# ---------------------------------------------------------------------------
# Deferred notification
# ---------------------------------------------------------------------------


async def test_deferred_notification_row_of_another_org_is_untouched(db_session, org_a, org_b, monkeypatch):
    import app.database
    from app.modules.notifications.models import Notification, NotificationType
    from app.modules.notifications.tasks import deliver_deferred_task

    monkeypatch.setattr(app.database, "async_session", TestingSessionLocal)
    org_b_id, user_a = org_b.org_id, org_a.user_id
    later = datetime.now(UTC) + timedelta(hours=3)
    row = Notification(
        org_id=org_a.org_id,
        user_id=user_a,
        type=NotificationType.INFO,
        title="Hi",
        message="Held back",
        deferred_until=later,
    )
    db_session.add(row)
    await db_session.commit()

    forged = {
        "id": str(row.id),
        "user_id": str(user_a),
        "org_id": str(org_b_id),
        "type": NotificationType.INFO.value,
        "title": "Hi",
        "message": "Held back",
    }
    await _run(deliver_deferred_task, notification=forged, push=False)
    assert (await _refetch(db_session, Notification, row.id)).deferred_until is not None


# ---------------------------------------------------------------------------
# Production pipeline alerts
# ---------------------------------------------------------------------------


async def test_pipeline_alert_for_another_orgs_task_notifies_nobody(db_session, org_a, org_b, monkeypatch):
    import app.database
    from app.modules.production_pipeline.models import Pipeline, PipelineStatus, PipelineTask
    from app.tasks import notifications as notification_tasks
    from app.tasks import production_pipeline

    monkeypatch.setattr(app.database, "async_session", TestingSessionLocal)
    sent: list[dict] = []
    monkeypatch.setattr(notification_tasks.create_in_app_notification_task, "delay", lambda **kw: sent.append(kw))
    org_a_id, org_b_id, user_a = org_a.org_id, org_b.org_id, org_a.user_id
    pipeline = Pipeline(org_id=org_a_id, book_id=uuid.uuid4(), name="Launch", status=PipelineStatus.ACTIVE)
    db_session.add(pipeline)
    await db_session.flush()
    ptask = PipelineTask(org_id=org_a_id, pipeline_id=pipeline.id, title="Edit", assignee_id=user_a)
    db_session.add(ptask)
    await db_session.commit()

    out = await _run(production_pipeline.send_overdue_alert, str(pipeline.id), str(ptask.id), org_id=str(org_b_id))
    assert out["status"] == "not_found" and sent == []

    out = await _run(production_pipeline.send_overdue_alert, str(pipeline.id), str(ptask.id), org_id=str(org_a_id))
    assert out["status"] == "sent"
    # The notification goes to the assignee in the pipeline's org (it used to
    # carry the pipeline id as both user_id and org_id).
    assert sent[0]["user_id"] == str(user_a) and sent[0]["org_id"] == str(org_a_id)


# ---------------------------------------------------------------------------
# Advertising: one campaign
# ---------------------------------------------------------------------------


async def test_campaign_sync_requires_its_org(org_a):
    from app.tasks import advertising

    with pytest.raises(MissingOrgIdError):
        await _run(advertising.sync_campaign_performance, campaign_id=str(uuid.uuid4()))


# ---------------------------------------------------------------------------
# Fan-out sweeps enqueue one org-scoped task per org
# ---------------------------------------------------------------------------


async def test_social_reminder_sweep_fans_out_with_each_org(db_session, org_a, org_b, monkeypatch):
    from app.models.marketing import SocialPlatform, SocialPost, SocialPostStatus
    from app.tasks import marketing, sweeps

    monkeypatch.setattr(sweeps, "_session_factory", lambda: TestingSessionLocal)
    sent: list[dict] = []
    monkeypatch.setattr(
        marketing.send_social_post_reminders, "apply_async", lambda kwargs=None, **_: sent.append(kwargs)
    )
    org_a_id, org_b_id = org_a.org_id, org_b.org_id
    for org, user in ((org_a_id, org_a.user_id), (org_b_id, org_b.user_id)):
        db_session.add(
            SocialPost(
                org_id=org,
                created_by=user,
                platform=next(iter(SocialPlatform)),
                content="Out soon",
                status=SocialPostStatus.SCHEDULED,
                scheduled_at=datetime.now(UTC) + timedelta(hours=2),
            )
        )
    await db_session.commit()

    out = await _run(sweeps.marketing_social_post_reminders)
    assert out["enqueued"] == 2
    assert sorted(k["org_id"] for k in sent) == sorted([str(org_a_id), str(org_b_id)])
