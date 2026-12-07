"""P-11: the proof_orders.poll Celery task is registered under its contract name.

Fails on main: app/tasks/proof_orders.py does not exist there, so the task is
not registered and the beat entry is not scheduled.
"""

from __future__ import annotations

import uuid


def test_poll_task_is_registered_under_contract_name(monkeypatch):
    from app.tasks import celery_app
    from app.tasks import proof_orders as task_module
    from app.tasks.config import available_platform_task_modules, platform_beat_schedule

    assert "proof_orders.poll" in celery_app.tasks
    assert "app.tasks.proof_orders" in available_platform_task_modules()
    assert platform_beat_schedule()["proof-orders-poll"]["task"] == "proof_orders.poll"

    seen = {}

    async def fake_poll(order_id):
        seen["order_id"] = order_id
        return {"polled": 0}

    monkeypatch.setattr(task_module, "_poll_async", fake_poll)
    oid = str(uuid.uuid4())
    # P-23: polling one order names its org (the SweepTask narrows to it).
    assert task_module.poll_proof_orders.run(order_id=oid, org_id=str(uuid.uuid4())) == {"polled": 0}
    assert seen["order_id"] == oid
