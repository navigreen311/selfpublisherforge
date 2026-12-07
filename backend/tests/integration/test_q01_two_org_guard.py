"""Q-01: two-org negative tests for the tables newly put under the tenant guard.

For each of the 14 org-owned tables Q-01 moved onto the guard, rows exist in
org A and org B; then

* acting as org A, a query with NO org filter returns only org A's rows;
* with no org context and no bypass, the query is refused;
* a bulk UPDATE without an org_id criterion is refused.

Plus the service paths that had to change: the explicit bypasses (API-key
authentication, the Stripe event row) and the org-scoped bulk writes
(notifications read-all, agent task/workflow transitions).

Every test here fails on main, where these tables are not tenant tables: the
unfiltered query returns both orgs' rows and nothing is refused.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update

from app.core.tenant import (
    TenantContextMissingError,
    UnscopedTenantWriteError,
    tenant_bypass,
    tenant_context,
)
from app.models.content import WritingSession
from app.models.organization import Invitation
from app.models.user import ApiKey
from app.modules.activity.models import ActivityLog
from app.modules.agent_system.models import (
    Agent,
    AgentBudget,
    AgentOrgControl,
    AgentTask,
    AgentType,
    AgentWorkflow,
    AuditAction,
    AuditTrail,
    TaskStatus,
    WorkflowStatus,
)
from app.modules.billing.models import BillingEvent, Invoice, Webhook
from app.modules.notifications.models import Notification, NotificationType


def _rows_for(org_id: uuid.UUID, user_id: uuid.UUID) -> list:
    """One row of every newly guarded model, owned by ``org_id``."""
    agent = Agent(id=uuid.uuid4(), org_id=org_id, agent_type=AgentType.RESEARCH, name="agent")
    return [
        agent,
        ActivityLog(org_id=org_id, user_id=user_id, action="test.action"),
        AgentOrgControl(org_id=org_id, emergency_stop_active=False),
        AgentBudget(org_id=org_id, agent_id=agent.id),
        AgentTask(org_id=org_id, agent_id=agent.id, title="task", created_by=user_id),
        AgentWorkflow(org_id=org_id, name="wf", created_by=user_id),
        ApiKey(
            org_id=org_id,
            created_by=user_id,
            key_hash=uuid.uuid4().hex,
            prefix="spf_test",
            name="key",
        ),
        AuditTrail(
            org_id=org_id,
            action=AuditAction.CONFIG_UPDATED,
            actor_id=user_id,
            resource_type="agent",
            resource_id=agent.id,
        ),
        BillingEvent(org_id=org_id, event_type="test", stripe_event_id=f"evt_{uuid.uuid4().hex}"),
        Invitation(org_id=org_id, email=f"{uuid.uuid4().hex[:8]}@example.com", role="writer"),
        Invoice(org_id=org_id, amount=Decimal("9.99")),
        Notification(
            org_id=org_id,
            user_id=user_id,
            type=NotificationType.INFO,
            title="t",
            message="m",
        ),
        Webhook(org_id=org_id, url="https://example.com/hook", events=["x"]),
        WritingSession(
            org_id=org_id,
            user_id=user_id,
            manuscript_id=uuid.uuid4(),
            book_id=uuid.uuid4(),
        ),
    ]


GUARDED_MODELS = [
    ActivityLog,
    Agent,
    AgentBudget,
    AgentOrgControl,
    AgentTask,
    AgentWorkflow,
    ApiKey,
    AuditTrail,
    BillingEvent,
    Invitation,
    Invoice,
    Notification,
    Webhook,
    WritingSession,
]


@pytest.fixture
async def two_orgs(db_session, org_a, org_b):
    with tenant_bypass("test seed: two orgs"):
        for org in (org_a, org_b):
            rows = _rows_for(org.org_id, org.user_id)
            db_session.add(rows[0])
            await db_session.flush()
            db_session.add_all(rows[1:])
            await db_session.flush()
    db_session.expunge_all()
    return db_session, org_a, org_b


@pytest.mark.parametrize("model", GUARDED_MODELS, ids=lambda m: m.__name__)
async def test_unfiltered_query_sees_only_own_org(two_orgs, model):
    db, org_a, org_b = two_orgs
    with tenant_bypass("test: both orgs really have a row"):
        total = await db.scalar(select(func.count()).select_from(model))
    assert total == 2

    with tenant_context(org_a.org_id):
        rows = (await db.execute(select(model))).scalars().all()
    assert len(rows) == 1
    assert rows[0].org_id == org_a.org_id

    with tenant_context(org_b.org_id):
        rows = (await db.execute(select(model))).scalars().all()
    assert [r.org_id for r in rows] == [org_b.org_id]


@pytest.mark.parametrize("model", GUARDED_MODELS, ids=lambda m: m.__name__)
async def test_query_without_context_is_refused(two_orgs, model):
    db, _, _ = two_orgs
    with pytest.raises(TenantContextMissingError):
        await db.execute(select(model))


async def test_bulk_update_must_name_org_id(two_orgs):
    db, org_a, org_b = two_orgs
    with tenant_context(org_a.org_id), pytest.raises(UnscopedTenantWriteError):
        await db.execute(update(Notification).values(title="x"))

    # Naming org_id is accepted and touches only that org's row.
    with tenant_context(org_a.org_id):
        await db.execute(update(Webhook).where(Webhook.org_id == org_a.org_id).values(url="https://example.com/a"))
    with tenant_bypass("test: read both orgs"):
        urls = dict((await db.execute(select(Webhook.org_id, Webhook.url))).all())
    assert urls[org_a.org_id] == "https://example.com/a"
    assert urls[org_b.org_id] == "https://example.com/hook"


# ---------------------------------------------------------------------------
# Service level
# ---------------------------------------------------------------------------


async def test_agent_service_list_does_not_return_other_org(two_orgs):
    """A by-id lookup of org B's agent, made as org A, finds nothing."""
    db, org_a, org_b = two_orgs
    with tenant_bypass("test: find org B's agent id"):
        b_agent = (await db.execute(select(Agent.id).where(Agent.org_id == org_b.org_id))).scalar_one()
    with tenant_context(org_a.org_id):
        found = (await db.execute(select(Agent).where(Agent.id == b_agent))).scalar_one_or_none()
    assert found is None


async def test_mark_all_as_read_is_scoped_to_current_org(two_orgs):
    from app.modules.notifications.service import mark_all_as_read

    db, org_a, org_b = two_orgs
    # Same user id on an org B notification: only the org A row may change.
    with tenant_bypass("test seed"):
        db.add(
            Notification(
                org_id=org_b.org_id,
                user_id=org_a.user_id,
                type=NotificationType.INFO,
                title="other org",
                message="m",
            )
        )
        await db.flush()
    with tenant_context(org_a.org_id):
        count = await mark_all_as_read(db, org_a.user_id)
    assert count == 1
    with tenant_bypass("test: read both orgs"):
        unread_b = await db.scalar(
            select(func.count())
            .select_from(Notification)
            .where(Notification.org_id == org_b.org_id, Notification.read_at.is_(None))
        )
    assert unread_b == 2


async def test_mark_all_as_read_without_context_is_refused(two_orgs):
    from app.modules.notifications.service import mark_all_as_read

    db, org_a, _ = two_orgs
    with pytest.raises(UnscopedTenantWriteError):
        await mark_all_as_read(db, org_a.user_id)


async def test_api_key_authentication_resolves_org_without_context(db_session, org_a, org_b):
    """API-key auth runs before any org context: it bypasses explicitly."""
    from app.modules.users.api_keys import authenticate_api_key, create_api_key

    with tenant_context(org_b.org_id):
        created = await create_api_key(db_session, org_id=org_b.org_id, owner_user_id=org_b.user_id, name="ci")
    raw = created["key"]
    # api_keys is guarded: an unbypassed lookup with no org context is refused...
    with pytest.raises(TenantContextMissingError):
        await db_session.execute(select(ApiKey).where(ApiKey.prefix == created["prefix"]))
    # ...yet authentication, which runs before the org is known, still works.
    principal = await authenticate_api_key(db_session, raw)
    assert principal["org_id"] == org_b.org_id


async def test_transition_task_and_workflow_work_inside_a_request_context(two_orgs):
    from app.modules.agent_system.cancellation import transition_task, transition_workflow

    db, org_a, _ = two_orgs
    with tenant_context(org_a.org_id):
        task = (await db.execute(select(AgentTask))).scalar_one()
        assert await transition_task(db, task, TaskStatus.RUNNING, from_statuses=(TaskStatus.PENDING,))
        assert task.status == TaskStatus.RUNNING
        wf = (await db.execute(select(AgentWorkflow))).scalar_one()
        assert await transition_workflow(db, wf, WorkflowStatus.CANCELLED, from_statuses=(WorkflowStatus.DRAFT,))


async def test_stripe_event_row_is_found_from_inside_the_org_context(db_session, org_a):
    """claim_event writes the row under UNRESOLVED_ORG_ID; the handler finds it."""
    from app.modules.billing.webhook_handlers import (
        UNRESOLVED_ORG_ID,
        _already_applied,
        _log_billing_event,
        claim_event,
    )

    event_id = f"evt_{uuid.uuid4().hex}"
    assert await claim_event(db_session, event_id, "invoice.paid")
    with tenant_context(org_a.org_id):
        # The guard hides the claim row (owned by UNRESOLVED_ORG_ID) from org A...
        hidden = (
            await db_session.execute(select(BillingEvent).where(BillingEvent.stripe_event_id == event_id))
        ).scalar_one_or_none()
        assert hidden is None
        # ...so the handlers must, and do, find it through an explicit bypass.
        await _log_billing_event(db_session, org_a.org_id, "invoice_paid", {"x": 1}, stripe_event_id=event_id)
        assert await _already_applied(db_session, event_id, "invoice_paid")
    with tenant_bypass("test: one row per Stripe event"):
        rows = (
            (await db_session.execute(select(BillingEvent).where(BillingEvent.stripe_event_id == event_id)))
            .scalars()
            .all()
        )
    assert len(rows) == 1
    assert rows[0].org_id == org_a.org_id != UNRESOLVED_ORG_ID
