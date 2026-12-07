"""P-12: the S3 export store and the Celery task wrappers.

Fails on main: ``app.modules.privacy.storage`` and ``app.tasks.privacy`` do not exist.
"""

from __future__ import annotations

import io
import uuid
from unittest.mock import MagicMock

import pytest
from celery.exceptions import Retry

from app.modules.privacy import storage
from app.tasks import privacy as tasks


def test_s3_store_writes_encrypted_private_objects_and_reads_them_back():
    client = MagicMock()
    client.get_object.return_value = {"Body": io.BytesIO(b"zip-bytes")}
    store = storage.S3ExportStore(client=client, bucket="b")

    store.put("k", b"zip-bytes")
    kwargs = client.put_object.call_args.kwargs
    assert kwargs["Bucket"] == "b" and kwargs["Key"] == "k"
    assert kwargs["ServerSideEncryption"] == "AES256"
    assert "ACL" not in kwargs  # never public

    assert store.get("k") == b"zip-bytes"
    store.delete("k")
    client.delete_object.assert_called_once_with(Bucket="b", Key="k")


def test_export_key_is_namespaced_by_org_and_user():
    o, u, r = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    assert storage.export_key(o, u, r) == f"privacy-exports/{o}/{u}/{r}.zip"


def test_export_task_runs_the_coroutine(monkeypatch):
    seen = []

    def fake_run(coro):
        seen.append(coro.cr_code.co_name)
        coro.close()
        return {"request_id": "x", "status": "ready"}

    monkeypatch.setattr(tasks, "_run_async", fake_run)
    assert tasks.export_user_data.run("x") == {"request_id": "x", "status": "ready"}
    assert seen == ["export_async"]


def test_erase_task_retries_on_failure(monkeypatch):
    def boom(coro):
        coro.close()
        raise RuntimeError("db down")

    monkeypatch.setattr(tasks, "_run_async", boom)
    monkeypatch.setattr(tasks.erase_user, "retry", MagicMock(side_effect=Retry()))
    with pytest.raises(Retry):
        tasks.erase_user.run("x", org_id=str(uuid.uuid4()))


def test_erase_task_requeues_an_early_delivery(monkeypatch):
    def fake_run(coro):
        coro.close()
        return {"results": {"rid": "not_due"}}

    requeued = []
    monkeypatch.setattr(tasks, "_run_async", fake_run)
    org = str(uuid.uuid4())
    monkeypatch.setattr(tasks, "_requeue_for_schedule", lambda rid, org_id: requeued.append((rid, org_id)))
    assert tasks.erase_user.run("rid", org_id=org) == {"results": {"rid": "not_due"}}
    assert requeued == [("rid", org)]


def test_run_async_runs_on_a_fresh_loop():
    async def answer():
        return 42

    assert tasks._run_async(answer()) == 42
