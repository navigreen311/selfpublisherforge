"""P-11: proof orders through the API, against Lulu contract fixtures.

Fails on main: /api/v1/proof-orders has no routes there (every call 404s/405s)
and the proof_orders tables do not exist.
"""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
from sqlalchemy import select

from app.core.tenant import tenant_bypass
from app.modules.proof_orders.vendors import lulu
from tests.p11_proof_orders.conftest import create_body, respond, seed_book_and_export

pytestmark = pytest.mark.asyncio

API = "/api/v1/proof-orders"


async def _create(client, tenant, book, export, **overrides):
    resp = await client.post(API, json=create_body(book, export, **overrides), headers=tenant.headers)
    return resp


async def _draft(client, db_session, org_a, lulu_api):
    book, export = await seed_book_and_export(db_session, org_a.org_id)
    resp = await _create(client, org_a, book, export)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _quoted(client, db_session, org_a, lulu_api):
    order = await _draft(client, db_session, org_a, lulu_api)
    lulu_api.post(lulu.COST_PATH).mock(return_value=respond("cost_calculation.json"))
    resp = await client.post(f"{API}/{order['id']}/quote", headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _submitted(client, db_session, org_a, lulu_api):
    order = await _quoted(client, db_session, org_a, lulu_api)
    lulu_api.post(lulu.JOBS_PATH).mock(return_value=respond("print_job_created.json", 201))
    resp = await client.post(
        f"{API}/{order['id']}/submit", json={"confirm_total": "12.39", "currency": "USD"}, headers=org_a.headers
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _rows(db_session, model, **where):
    with tenant_bypass("pytest: inspect P-11 rows"):
        stmt = select(model).execution_options(populate_existing=True)
        for k, v in where.items():
            stmt = stmt.where(getattr(model, k) == v)
        return (await db_session.execute(stmt)).scalars().all()


# ---------------------------------------------------------------------------
# No vendor configured
# ---------------------------------------------------------------------------


async def test_no_vendor_configured_returns_503_with_reason(client, db_session, org_a, vendor_unset):
    book, export = await seed_book_and_export(db_session, org_a.org_id)
    resp = await _create(client, org_a, book, export)
    assert resp.status_code == 503
    body = resp.json()
    assert body["error"]["code"] == "PROOF_VENDOR_NOT_CONFIGURED"
    assert "no mock print vendor" in body["error"]["message"]

    info = await client.get(f"{API}/vendor", headers=org_a.headers)
    assert info.status_code == 200
    assert info.json()["configured"] is False


async def test_lulu_without_credentials_is_503(client, db_session, org_a, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "PROOF_VENDOR", "lulu")
    monkeypatch.delenv("LULU_CLIENT_KEY", raising=False)
    monkeypatch.delenv("LULU_CLIENT_SECRET", raising=False)
    book, export = await seed_book_and_export(db_session, org_a.org_id)
    resp = await _create(client, org_a, book, export)
    assert resp.status_code == 503
    assert "LULU_CLIENT_KEY" in resp.json()["error"]["message"]


# ---------------------------------------------------------------------------
# Print-ready export required
# ---------------------------------------------------------------------------


async def test_book_without_print_export_is_refused(client, db_session, org_a, lulu_api):
    book, _ = await seed_book_and_export(db_session, org_a.org_id, with_export=False)
    resp = await client.post(API, json=create_body(book, None), headers=org_a.headers)
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "PRINT_EXPORT_REQUIRED"
    assert "no completed print-ready PDF export" in resp.json()["error"]["message"]


@pytest.mark.parametrize(
    ("fmt", "status"),
    [("epub", "completed"), ("pdf", "processing"), ("pdf", "failed")],
)
async def test_non_print_ready_export_is_refused(client, db_session, org_a, lulu_api, fmt, status):
    book, export = await seed_book_and_export(db_session, org_a.org_id, fmt=fmt, status=status)
    resp = await _create(client, org_a, book, export)
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "PRINT_EXPORT_REQUIRED"


async def test_print_exports_lists_only_completed_pdfs(client, db_session, org_a, org_b, lulu_api):
    book, export = await seed_book_and_export(db_session, org_a.org_id)
    await seed_book_and_export(db_session, org_a.org_id, fmt="epub")
    await seed_book_and_export(db_session, org_b.org_id)
    resp = await client.get(f"{API}/print-exports", headers=org_a.headers)
    assert resp.status_code == 200
    assert [e["export_job_id"] for e in resp.json()] == [str(export.id)]


# ---------------------------------------------------------------------------
# Quote -> submit through the adapter
# ---------------------------------------------------------------------------


async def test_create_quote_submit_happy_path(client, db_session, org_a, lulu_api):
    from app.models.platform import PlatformAuditLog

    order = await _draft(client, db_session, org_a, lulu_api)
    assert order["status"] == "draft"
    assert order["quote"] is None
    assert order["shipping_address"]["country_code"] == "US"

    # Submitting without a quote is refused: the price must be shown first.
    early = await client.post(
        f"{API}/{order['id']}/submit", json={"confirm_total": "12.39", "currency": "USD"}, headers=org_a.headers
    )
    assert early.status_code == 409

    cost = lulu_api.post(lulu.COST_PATH).mock(return_value=respond("cost_calculation.json"))
    quoted = (await client.post(f"{API}/{order['id']}/quote", headers=org_a.headers)).json()
    assert quoted["quote"]["total"] == "12.39"
    assert quoted["quote"]["shipping"] == "4.99"
    assert quoted["quote"]["subtotal"] == "6.48"
    assert quoted["quote"]["tax"] == "0.92"
    assert quoted["quote"]["currency"] == "USD"
    sent = json.loads(cost.calls.last.request.content)
    assert sent["line_items"][0]["page_count"] == 120
    assert sent["shipping_option"] == "MAIL"

    jobs = lulu_api.post(lulu.JOBS_PATH).mock(return_value=respond("print_job_created.json", 201))
    resp = await client.post(
        f"{API}/{order['id']}/submit", json={"confirm_total": "12.39", "currency": "USD"}, headers=org_a.headers
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "submitted"
    assert body["vendor_order_id"] == "12345"
    assert body["vendor_status"] == "CREATED"
    assert body["submitted_at"] is not None
    assert [(h["from_status"], h["to_status"]) for h in body["history"]] == [(None, "draft"), ("draft", "submitted")]

    job_req = json.loads(jobs.calls.last.request.content)
    assert job_req["external_id"] == order["id"]
    assert job_req["line_items"][0]["printable_normalization"]["interior"]["source_url"].endswith("book.pdf")
    assert job_req["shipping_address"]["postcode"] == "62701"
    assert jobs.calls.last.request.headers["Authorization"] == "Bearer contract-fixture-token"

    audits = await _rows(db_session, PlatformAuditLog, action="proof_order.submitted")
    assert len(audits) == 1
    assert audits[0].metadata_["outcome"] == "submitted"
    assert "ada@example.test" not in json.dumps(audits[0].metadata_)


async def test_status_change_emits_event_without_pii(client, db_session, org_a, lulu_api):
    from app.models.platform import PlatformEvent

    order = await _submitted(client, db_session, org_a, lulu_api)
    events = await _rows(db_session, PlatformEvent, event_type="proof_order.status_changed")
    assert [(e.payload["from_status"], e.payload["to_status"]) for e in events] == [("draft", "submitted")]
    assert events[0].org_id == org_a.org_id
    assert events[0].payload["proof_order_id"] == order["id"]
    assert "Springfield" not in json.dumps(events[0].payload)


async def test_submit_with_mismatched_total_is_refused(client, db_session, org_a, lulu_api):
    order = await _quoted(client, db_session, org_a, lulu_api)
    jobs = lulu_api.post(lulu.JOBS_PATH).mock(return_value=respond("print_job_created.json", 201))
    resp = await client.post(
        f"{API}/{order['id']}/submit", json={"confirm_total": "9.99", "currency": "USD"}, headers=org_a.headers
    )
    assert resp.status_code == 409
    assert "does not match" in resp.json()["error"]["message"]
    assert not jobs.called


async def test_vendor_rejection_on_submit_fails_order_with_reason(client, db_session, org_a, lulu_api):
    from app.models.platform import PlatformAuditLog

    order = await _quoted(client, db_session, org_a, lulu_api)
    lulu_api.post(lulu.JOBS_PATH).mock(return_value=respond("error_400_address.json", 400))
    resp = await client.post(
        f"{API}/{order['id']}/submit", json={"confirm_total": "12.39", "currency": "USD"}, headers=org_a.headers
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "failed"
    assert body["failed_at"] is not None
    assert "Postcode is not valid" in body["failure_reason"]
    assert body["history"][-1]["to_status"] == "failed"
    audits = await _rows(db_session, PlatformAuditLog, action="proof_order.submitted")
    assert audits[0].metadata_["outcome"] == "failed"


async def test_vendor_unreachable_on_submit_fails_with_dashboard_hint(client, db_session, org_a, lulu_api):
    order = await _quoted(client, db_session, org_a, lulu_api)
    lulu_api.post(lulu.JOBS_PATH).mock(side_effect=httpx.ConnectTimeout("boom"))
    body = (
        await client.post(
            f"{API}/{order['id']}/submit", json={"confirm_total": "12.39", "currency": "USD"}, headers=org_a.headers
        )
    ).json()
    assert body["status"] == "failed"
    assert order["id"] in body["failure_reason"]


async def test_vendor_error_on_quote_is_502_and_order_stays_draft(client, db_session, org_a, lulu_api):
    order = await _draft(client, db_session, org_a, lulu_api)
    lulu_api.post(lulu.COST_PATH).mock(return_value=httpx.Response(503, text="maintenance"))
    resp = await client.post(f"{API}/{order['id']}/quote", headers=org_a.headers)
    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "PROOF_VENDOR_ERROR"
    detail = (await client.get(f"{API}/{order['id']}", headers=org_a.headers)).json()
    assert detail["status"] == "draft"
    assert detail["quote"] is None


# ---------------------------------------------------------------------------
# Polling
# ---------------------------------------------------------------------------


async def test_poll_task_advances_status_and_timestamps(client, db_session, org_a, lulu_api, monkeypatch):
    from app.modules.proof_orders.models import ProofOrder
    from app.modules.proof_orders.service import poll_orders

    order = await _submitted(client, db_session, org_a, lulu_api)
    status_route = lulu_api.get(f"{lulu.JOBS_PATH}12345/")

    status_route.mock(return_value=respond("print_job_in_production.json"))
    with tenant_bypass("pytest: poll as the worker does"):
        counts = await poll_orders(db_session)
        await db_session.commit()
    assert counts["advanced"] == 1

    status_route.mock(return_value=respond("print_job_shipped.json"))
    with tenant_bypass("pytest: poll as the worker does"):
        await poll_orders(db_session)
        # A second poll with nothing new changes nothing.
        again = await poll_orders(db_session)
        await db_session.commit()
    assert again["unchanged"] == 1

    detail = (await client.get(f"{API}/{order['id']}", headers=org_a.headers)).json()
    assert detail["status"] == "shipped"
    assert detail["in_production_at"] is not None
    assert detail["shipped_at"] is not None
    assert detail["tracking_url"] == "https://tracking.example.test/1Z999"
    assert [h["to_status"] for h in detail["history"]] == ["draft", "submitted", "in_production", "shipped"]
    assert all(h["source"] == "vendor" for h in detail["history"][2:])

    rows = await _rows(db_session, ProofOrder, id=uuid.UUID(order["id"]))
    assert rows[0].vendor_status == "SHIPPED"


async def test_poll_walks_a_forward_jump_one_step_at_a_time(client, db_session, org_a, lulu_api):
    from app.modules.proof_orders.service import poll_orders

    order = await _submitted(client, db_session, org_a, lulu_api)
    lulu_api.get(f"{lulu.JOBS_PATH}12345/").mock(return_value=respond("print_job_shipped.json"))
    with tenant_bypass("pytest: poll"):
        await poll_orders(db_session)
        await db_session.commit()
    detail = (await client.get(f"{API}/{order['id']}", headers=org_a.headers)).json()
    steps = [(h["from_status"], h["to_status"]) for h in detail["history"]][2:]
    assert steps == [("submitted", "in_production"), ("in_production", "shipped")]
    assert detail["history"][2]["detail"].startswith("Inferred")


async def test_poll_vendor_rejection_fails_order_with_reason(client, db_session, org_a, lulu_api):
    from app.modules.proof_orders.service import poll_orders

    order = await _submitted(client, db_session, org_a, lulu_api)
    lulu_api.get(f"{lulu.JOBS_PATH}12345/").mock(return_value=respond("print_job_rejected.json"))
    with tenant_bypass("pytest: poll"):
        await poll_orders(db_session)
        await db_session.commit()
    detail = (await client.get(f"{API}/{order['id']}", headers=org_a.headers)).json()
    assert detail["status"] == "failed"
    assert "fonts not embedded" in detail["failure_reason"]


async def test_poll_refuses_a_backwards_vendor_status(client, db_session, org_a, lulu_api):
    from app.modules.proof_orders.service import poll_orders

    order = await _submitted(client, db_session, org_a, lulu_api)
    route = lulu_api.get(f"{lulu.JOBS_PATH}12345/")
    route.mock(return_value=respond("print_job_shipped.json"))
    with tenant_bypass("pytest: poll"):
        await poll_orders(db_session)
        route.mock(return_value=respond("print_job_in_production.json"))
        counts = await poll_orders(db_session)
        await db_session.commit()
    assert counts == {"polled": 1, "advanced": 0, "unchanged": 0, "refused": 1, "errors": 0}
    detail = (await client.get(f"{API}/{order['id']}", headers=org_a.headers)).json()
    assert detail["status"] == "shipped"


async def test_poll_with_no_vendor_configured_does_nothing(db_session, vendor_unset):
    from app.modules.proof_orders.service import poll_orders

    with tenant_bypass("pytest: poll"):
        result = await poll_orders(db_session)
    assert result["polled"] == 0
    assert "PROOF_VENDOR" in result["skipped"]


async def test_poll_task_body_commits_through_its_own_session(client, db_session, org_a, lulu_api, monkeypatch):
    """_poll_async opens a session, polls, commits -- what the worker runs."""
    from app.tasks import proof_orders as task_module
    from tests.conftest import TestingSessionLocal

    order = await _submitted(client, db_session, org_a, lulu_api)
    lulu_api.get(f"{lulu.JOBS_PATH}12345/").mock(return_value=respond("print_job_in_production.json"))
    monkeypatch.setattr(task_module, "async_session", TestingSessionLocal)
    with tenant_bypass("celery task proof_orders.poll"):
        result = await task_module._poll_async(None)
    assert result["advanced"] == 1
    detail = (await client.get(f"{API}/{order['id']}", headers=org_a.headers)).json()
    assert detail["status"] == "in_production"


async def test_refresh_endpoint_polls_one_order(client, db_session, org_a, lulu_api):
    order = await _submitted(client, db_session, org_a, lulu_api)
    lulu_api.get(f"{lulu.JOBS_PATH}12345/").mock(return_value=respond("print_job_in_production.json"))
    resp = await client.post(f"{API}/{order['id']}/refresh", headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "in_production"


# ---------------------------------------------------------------------------
# Cancel, delivered, illegal transitions
# ---------------------------------------------------------------------------


async def test_cancel_draft_locally_and_audits(client, db_session, org_a, lulu_api):
    from app.models.platform import PlatformAuditLog

    order = await _draft(client, db_session, org_a, lulu_api)
    resp = await client.post(f"{API}/{order['id']}/cancel", headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "cancelled"
    assert resp.json()["cancelled_at"] is not None
    assert len(await _rows(db_session, PlatformAuditLog, action="proof_order.cancelled")) == 1


async def test_cancel_submitted_calls_vendor(client, db_session, org_a, lulu_api):
    order = await _submitted(client, db_session, org_a, lulu_api)
    route = lulu_api.put(f"{lulu.JOBS_PATH}12345/status/").mock(return_value=respond("status_canceled.json"))
    resp = await client.post(f"{API}/{order['id']}/cancel", headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "cancelled"
    assert json.loads(route.calls.last.request.content) == {"name": "CANCELED"}


async def test_cancel_refused_by_vendor_is_409_and_order_unchanged(client, db_session, org_a, lulu_api):
    order = await _submitted(client, db_session, org_a, lulu_api)
    lulu_api.put(f"{lulu.JOBS_PATH}12345/status/").mock(return_value=respond("error_400_cancel.json", 400))
    resp = await client.post(f"{API}/{order['id']}/cancel", headers=org_a.headers)
    assert resp.status_code == 409
    assert "IN_PRODUCTION" in resp.json()["error"]["message"]
    assert (await client.get(f"{API}/{order['id']}", headers=org_a.headers)).json()["status"] == "submitted"


async def test_cancel_after_production_started_is_refused(client, db_session, org_a, lulu_api):
    order = await _submitted(client, db_session, org_a, lulu_api)
    lulu_api.get(f"{lulu.JOBS_PATH}12345/").mock(return_value=respond("print_job_in_production.json"))
    await client.post(f"{API}/{order['id']}/refresh", headers=org_a.headers)
    cancel_route = lulu_api.put(f"{lulu.JOBS_PATH}12345/status/")
    resp = await client.post(f"{API}/{order['id']}/cancel", headers=org_a.headers)
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "ILLEGAL_TRANSITION"
    assert "before production" in resp.json()["error"]["message"]
    assert not cancel_route.called


async def test_illegal_transitions_via_api_are_refused(client, db_session, org_a, lulu_api):
    order = await _draft(client, db_session, org_a, lulu_api)
    # draft -> delivered is not a transition.
    resp = await client.post(f"{API}/{order['id']}/mark-delivered", headers=org_a.headers)
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "ILLEGAL_TRANSITION"
    # Nothing to refresh for a draft.
    assert (await client.post(f"{API}/{order['id']}/refresh", headers=org_a.headers)).status_code == 409
    # A cancelled order cannot be quoted or submitted again.
    await client.post(f"{API}/{order['id']}/cancel", headers=org_a.headers)
    assert (await client.post(f"{API}/{order['id']}/quote", headers=org_a.headers)).status_code == 409
    resp = await client.post(
        f"{API}/{order['id']}/submit", json={"confirm_total": "12.39", "currency": "USD"}, headers=org_a.headers
    )
    assert resp.status_code == 409


async def test_mark_delivered_after_shipped(client, db_session, org_a, lulu_api):
    order = await _submitted(client, db_session, org_a, lulu_api)
    lulu_api.get(f"{lulu.JOBS_PATH}12345/").mock(return_value=respond("print_job_shipped.json"))
    await client.post(f"{API}/{order['id']}/refresh", headers=org_a.headers)
    resp = await client.post(f"{API}/{order['id']}/mark-delivered", headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "delivered"
    assert resp.json()["delivered_at"] is not None
    assert resp.json()["can_cancel"] is False


# ---------------------------------------------------------------------------
# Two orgs
# ---------------------------------------------------------------------------


async def test_org_b_cannot_see_or_act_on_org_a_orders(client, db_session, org_a, org_b, lulu_api):
    from app.modules.proof_orders.models import ProofOrder

    order = await _quoted(client, db_session, org_a, lulu_api)
    oid = order["id"]

    assert (await client.get(API, headers=org_b.headers)).json() == []
    assert len((await client.get(API, headers=org_a.headers)).json()) == 1
    assert (await client.get(f"{API}/{oid}", headers=org_b.headers)).status_code == 404
    for action in ("quote", "cancel", "refresh", "mark-delivered"):
        resp = await client.post(f"{API}/{oid}/{action}", headers=org_b.headers)
        assert resp.status_code == 404, (action, resp.text)
    resp = await client.post(
        f"{API}/{oid}/submit", json={"confirm_total": "12.39", "currency": "USD"}, headers=org_b.headers
    )
    assert resp.status_code == 404

    rows = await _rows(db_session, ProofOrder, id=uuid.UUID(oid))
    assert rows[0].status == "draft"


async def test_org_b_cannot_order_from_org_a_book_or_export(client, db_session, org_a, org_b, lulu_api):
    book_a, export_a = await seed_book_and_export(db_session, org_a.org_id)
    book_b, _ = await seed_book_and_export(db_session, org_b.org_id)
    # Org A's book: not found for org B.
    assert (await _create(client, org_b, book_a, export_a)).status_code == 404
    # Org B's own book with org A's export: refused, nothing leaks.
    resp = await _create(client, org_b, book_b, export_a)
    assert resp.status_code in (404, 422)
    assert str(export_a.id) not in resp.text


async def test_viewer_cannot_create_orders(client, db_session, org_a, lulu_api):
    from datetime import UTC, datetime, timedelta

    from app.core.security import create_access_token
    from app.models.user import User, UserSession

    with tenant_bypass("pytest: seed viewer"):
        viewer = User(
            id=uuid.uuid4(),
            org_id=org_a.org_id,
            email="viewer@org-a.test",
            password_hash="x",
            name="Viewer",
            role="viewer",
            is_active=True,
        )
        db_session.add(viewer)
        await db_session.flush()
        sess = UserSession(id=uuid.uuid4(), user_id=viewer.id, expires_at=datetime.now(UTC) + timedelta(days=1))
        db_session.add(sess)
        await db_session.commit()
    token = create_access_token(
        {"sub": str(viewer.id), "org_id": str(org_a.org_id), "role": "viewer", "sid": str(sess.id)}
    )
    book, export = await seed_book_and_export(db_session, org_a.org_id)
    resp = await client.post(API, json=create_body(book, export), headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403
    assert (await client.get(API, headers={"Authorization": f"Bearer {token}"})).status_code == 200


async def test_create_validates_address_and_cover_url(client, db_session, org_a, lulu_api):
    book, export = await seed_book_and_export(db_session, org_a.org_id)
    bad_cover = await _create(client, org_a, book, export, cover_url="http://insecure.example.test/c.pdf")
    assert bad_cover.status_code == 422
    addr = create_body(book, export)["shipping_address"]
    addr.pop("phone_number")
    assert (await _create(client, org_a, book, export, shipping_address=addr)).status_code == 422
    assert (await _create(client, org_a, book, export, quantity=50)).status_code == 422
