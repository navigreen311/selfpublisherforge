"""P-15 (T-036): knowledge vault SSRF fix, database search fallback, durable indexing.

Fail on main (each group says why):

* SSRF -- main fetched any URL with a plain httpx client that followed
  redirects, so the metadata/private/redirect-to-private URLs below *return
  the secret page* there instead of raising ``UnsafeURLError``.
* Fallback -- main's ``full_text_search`` re-raised whatever Elasticsearch
  raised; there was no database path and no ``backend`` field.
* Durable queue -- main kept failed index work in a class-level set
  (``KnowledgeService._pending_reindex``); nothing reached the database, so a
  new process (or service instance after a restart) had nothing to retry.

DNS is faked by patching ``safe_fetch._resolve``; HTTP by respx. No test
touches the network or a real Elasticsearch.
"""

from __future__ import annotations

import base64
import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import elastic_transport
import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.config import get_settings
from app.core import safe_fetch
from app.core.safe_fetch import UnsafeURLError
from app.modules.knowledge_vault import db_search, importer
from app.modules.knowledge_vault import service as service_module
from app.modules.knowledge_vault.models import FTS_INDEX_SQL, KnowledgeEntry, KnowledgeIndexOutbox
from app.modules.knowledge_vault.schemas import CreateEntryRequest, UpdateEntryRequest
from app.modules.knowledge_vault.search import KnowledgeSearchService, SearchUnavailableError
from app.modules.knowledge_vault.service import KnowledgeService

PUBLIC_IP = "93.184.216.34"
SECRET = "<html><title>creds</title>AWS_SECRET_ACCESS_KEY=abc123</html>"


# ── Fakes ────────────────────────────────────────────────────────


class FakeSearch:
    """A stand-in for KnowledgeSearchService that can be up or down."""

    def __init__(self, up: bool = True, configured: bool = True):
        self.up = up
        self.is_configured = configured
        self.docs: dict[str, dict[str, Any]] = {}
        self.deleted: list[str] = []
        self.search_calls = 0

    def _check(self) -> None:
        if not self.up:
            raise elastic_transport.ConnectionError("Connection refused")

    async def index_entry(self, entry_dict: dict[str, Any]) -> None:
        self._check()
        self.docs[str(entry_dict["id"])] = entry_dict

    async def delete_entry(self, entry_id: str) -> None:
        self._check()
        self.docs.pop(entry_id, None)
        self.deleted.append(entry_id)

    async def search(self, org_id, query, tags=None, source_type=None, limit=20, offset=0):
        self.search_calls += 1
        self._check()
        hits = [
            {
                "id": d["id"],
                "title": d["title"],
                "content_snippet": d["content"][:200],
                "source_type": d.get("source_type", "manual"),
                "tags": d.get("tags", []),
                "score": 1.0,
                "credibility_score": None,
                "created_at": None,
            }
            for d in self.docs.values()
            if d["org_id"] == org_id and query.lower() in (d["title"] + " " + d["content"]).lower()
        ]
        return {"hits": hits[offset : offset + limit], "total": len(hits), "backend": "elasticsearch"}

    async def close(self) -> None:
        pass


@pytest.fixture
def dns(monkeypatch):
    table: dict[str, list[str]] = {}

    async def fake_resolve(host: str, port: int) -> list[str]:
        if host not in table:
            raise OSError(f"no such host {host}")
        return table[host]

    monkeypatch.setattr(safe_fetch, "_resolve", fake_resolve)
    return table


@pytest.fixture(autouse=True)
def _no_private_fetch(monkeypatch):
    monkeypatch.setattr(get_settings(), "SAFE_FETCH_ALLOW_PRIVATE", False)


def _entry_payload(title: str, content: str, **kw: Any) -> CreateEntryRequest:
    return CreateEntryRequest(title=title, content=content, **kw)


# ═════════════════════════════════════════════════════════════════
# SSRF (CodeQL #6)
# ═════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data/iam/security-credentials/",
        "http://127.0.0.1/admin",
        "http://10.0.0.5/internal",
        "http://[::1]/admin",
    ],
)
async def test_importer_refuses_private_and_metadata_addresses(url):
    with respx.mock(assert_all_called=False) as router:
        route = router.get(url).mock(return_value=httpx.Response(200, text=SECRET))
        with pytest.raises(UnsafeURLError):
            await importer.extract_from_url(url)
        assert not route.called


async def test_importer_refuses_a_hostname_that_resolves_private(dns):
    dns["intranet.example.com"] = ["192.168.1.10"]
    with respx.mock(assert_all_called=False) as router:
        router.get(url__regex=r".*").mock(return_value=httpx.Response(200, text=SECRET))
        with pytest.raises(UnsafeURLError, match="non-public"):
            await importer.extract_from_url("http://intranet.example.com/wiki")


async def test_importer_refuses_redirect_to_private(dns):
    dns["blog.example.com"] = [PUBLIC_IP]
    redirect = httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
    with respx.mock(assert_all_called=False) as router:
        router.get("http://blog.example.com/post").mock(return_value=redirect)
        router.get(f"http://{PUBLIC_IP}/post").mock(return_value=redirect)
        metadata = router.get("http://169.254.169.254/latest/meta-data/").mock(
            return_value=httpx.Response(200, text=SECRET)
        )
        with pytest.raises(UnsafeURLError):
            await importer.extract_from_url("http://blog.example.com/post")
        assert not metadata.called


async def test_importer_fetches_a_public_page_pinned_to_the_checked_ip(dns):
    dns["blog.example.com"] = [PUBLIC_IP]
    html = "<html><head><title>Writing Tips</title></head><body><p>Show, don't tell.</p></body></html>"
    with respx.mock(assert_all_called=False) as router:
        route = router.get(f"http://{PUBLIC_IP}/tips").mock(return_value=httpx.Response(200, text=html))
        result = await importer.extract_from_url("http://blog.example.com/tips")
    assert route.called
    assert route.calls.last.request.headers["host"] == "blog.example.com"
    assert result["title"] == "Writing Tips"
    assert "Show, don't tell." in result["content"]
    assert result["source_url"] == "http://blog.example.com/tips"


async def test_importer_non_2xx_raises_import_fetch_error(dns):
    dns["blog.example.com"] = [PUBLIC_IP]
    with respx.mock(assert_all_called=False) as router:
        router.get(f"http://{PUBLIC_IP}/gone").mock(return_value=httpx.Response(404, text="nope"))
        with pytest.raises(importer.ImportFetchError, match="404"):
            await importer.extract_from_url("http://blog.example.com/gone")


async def test_standalone_import_from_url_also_refuses_metadata():
    """service.import_from_url had its own copy of the unsafe httpx fetch."""
    url = "http://169.254.169.254/latest/meta-data/"
    with respx.mock(assert_all_called=False) as router:
        router.get(url).mock(return_value=httpx.Response(200, text=SECRET))
        with pytest.raises(UnsafeURLError):
            await service_module.import_from_url(MagicMock(), uuid.uuid4(), url)


@pytest.mark.parametrize("endpoint", ["/api/v1/knowledge/import-url", "/api/v1/knowledge/import"])
async def test_import_endpoints_return_400_for_a_metadata_url(client, org_a, db_session, endpoint, tenant_ctx):
    url = "http://169.254.169.254/latest/meta-data/"
    with (
        respx.mock(assert_all_called=False) as router,
        patch.object(importer, "extract_key_facts", new=AsyncMock(return_value={"key_facts": "", "tags": []})),
        patch.object(service_module, "KnowledgeSearchService", new=lambda: FakeSearch()),
    ):
        router.get(url).mock(return_value=httpx.Response(200, text=SECRET))
        resp = await client.post(endpoint, json={"url": url}, headers=org_a.headers)
    assert resp.status_code == 400, resp.text
    assert "not allowed" in resp.json()["detail"]
    with tenant_ctx(org_a.org_id):
        rows = (await db_session.execute(select(KnowledgeEntry))).scalars().all()
    assert rows == []


async def test_import_endpoint_maps_upstream_failure_to_502(client, org_a, dns):
    dns["blog.example.com"] = [PUBLIC_IP]
    with (
        respx.mock(assert_all_called=False) as router,
        patch.object(service_module, "KnowledgeSearchService", new=lambda: FakeSearch()),
    ):
        router.get(f"http://{PUBLIC_IP}/down").mock(side_effect=httpx.ConnectError("boom internal-host:8080"))
        resp = await client.post(
            "/api/v1/knowledge/import-url", json={"url": "http://blog.example.com/down"}, headers=org_a.headers
        )
    assert resp.status_code == 502
    assert "internal-host" not in resp.json()["detail"]


async def test_file_import_still_works(client, org_a):
    content = base64.b64encode(b"Notes about cozy mysteries.").decode()
    with patch.object(service_module, "KnowledgeSearchService", new=lambda: FakeSearch()):
        resp = await client.post(
            "/api/v1/knowledge/import",
            json={"file_name": "notes.txt", "file_content_base64": content, "extract_facts": False},
            headers=org_a.headers,
        )
    assert resp.status_code == 201, resp.text
    assert resp.json()["title"] == "notes"


# ═════════════════════════════════════════════════════════════════
# Search fallback
# ═════════════════════════════════════════════════════════════════


async def _seed(db_session, tenant_ctx, org_id, items):
    """Create entries through the service while ES is up (nothing left queued)."""
    with tenant_ctx(org_id):
        svc = KnowledgeService(db_session, search=FakeSearch(up=True))
        for title, content, tags in items:
            await svc.create_entry(org_id, _entry_payload(title, content, tags=tags))
        await db_session.commit()


async def test_es_down_search_is_served_by_the_database(db_session, org_a, org_b, tenant_ctx):
    await _seed(
        db_session,
        tenant_ctx,
        org_a.org_id,
        [
            ("Romance tropes", "Enemies to lovers sells.", ["romance"]),
            ("Cover notes", "A romance cover needs a couple.", ["design"]),
            ("Ads", "Amazon ads budgets.", []),
        ],
    )
    await _seed(db_session, tenant_ctx, org_b.org_id, [("Org B romance secrets", "romance romance", [])])

    with tenant_ctx(org_a.org_id):
        down = FakeSearch(up=False)
        result = await KnowledgeService(db_session, search=down).full_text_search(org_a.org_id, "romance")
    assert down.search_calls == 1  # ES was tried first
    assert result["backend"] == "sql_like"
    assert result["total"] == 2
    titles = [h["title"] for h in result["hits"]]
    assert titles[0] == "Romance tropes"  # title hits outrank content hits
    assert "Org B romance secrets" not in titles


async def test_fallback_filters_tags_source_type_and_paginates(db_session, org_a, tenant_ctx):
    await _seed(
        db_session,
        tenant_ctx,
        org_a.org_id,
        [("Plot a", "plot structure", ["craft"]), ("Plot b", "plot beats", ["craft"]), ("Plot c", "plot", ["misc"])],
    )
    with tenant_ctx(org_a.org_id):
        svc = KnowledgeService(db_session, search=FakeSearch(up=False))
        tagged = await svc.full_text_search(org_a.org_id, "plot", tags=["craft"])
        page = await svc.full_text_search(org_a.org_id, "plot", limit=1, offset=1)
        by_source = await svc.full_text_search(org_a.org_id, "plot", source_type="url")
        multi = await svc.full_text_search(org_a.org_id, "plot beats")
        wildcard = await svc.full_text_search(org_a.org_id, "%")
    assert tagged["total"] == 2
    assert page["total"] == 3 and len(page["hits"]) == 1
    assert by_source["total"] == 0
    assert [h["title"] for h in multi["hits"]] == ["Plot b"]  # every word must match
    assert wildcard["total"] == 0  # LIKE metacharacters are escaped


async def test_unconfigured_es_uses_the_database_without_trying_es(db_session, org_a, tenant_ctx, monkeypatch):
    monkeypatch.setattr(get_settings(), "ELASTICSEARCH_URL", "")
    search = KnowledgeSearchService()
    assert search.is_configured is False
    with pytest.raises(SearchUnavailableError):
        await search.index_entry({"id": "x"})
    await search.close()  # no client, no error

    with tenant_ctx(org_a.org_id):
        svc = KnowledgeService(db_session, search=search)
        entry = await svc.create_entry(org_a.org_id, _entry_payload("Unindexed", "searchable words"))
        assert entry.search_index_status == "pending_index"
        assert await svc.reindex_pending() == {"pending": 0, "succeeded": 0, "failed": 0, "failed_ids": []}
        result = await svc.full_text_search(org_a.org_id, "searchable")
    assert result["backend"] == "sql_like"
    assert [h["title"] for h in result["hits"]] == ["Unindexed"]


async def test_es_up_serves_from_es_and_names_it(db_session, org_a, tenant_ctx):
    with tenant_ctx(org_a.org_id):
        up = FakeSearch(up=True)
        svc = KnowledgeService(db_session, search=up)
        await svc.create_entry(org_a.org_id, _entry_payload("Indexed", "in elastic"))
        result = await svc.full_text_search(org_a.org_id, "elastic")
    assert result["backend"] == "elasticsearch"
    assert result["total"] == 1


async def test_search_endpoint_falls_back_and_never_crosses_orgs(client, db_session, org_a, org_b, tenant_ctx):
    await _seed(db_session, tenant_ctx, org_a.org_id, [("A's KDP notes", "kdp royalties", [])])
    await _seed(db_session, tenant_ctx, org_b.org_id, [("B's KDP notes", "kdp royalties", [])])
    with patch.object(service_module, "KnowledgeSearchService", new=lambda: FakeSearch(up=False)):
        resp_a = await client.post("/api/v1/knowledge/search", json={"query": "kdp"}, headers=org_a.headers)
        resp_b = await client.post("/api/v1/knowledge/search", json={"query": "kdp"}, headers=org_b.headers)
    assert resp_a.status_code == 200, resp_a.text
    body_a, body_b = resp_a.json(), resp_b.json()
    assert body_a["backend"] == "sql_like"
    assert [h["title"] for h in body_a["hits"]] == ["A's KDP notes"]
    assert [h["title"] for h in body_b["hits"]] == ["B's KDP notes"]


async def test_es_path_scopes_the_query_to_the_org():
    """Two-org negative on the Elasticsearch backend: the org term is mandatory."""
    es = MagicMock()
    es.search = AsyncMock(return_value={"hits": {"hits": [], "total": {"value": 0}}})
    org = str(uuid.uuid4())
    result = await KnowledgeSearchService(es_client=es).search(org, "anything")
    query = es.search.await_args.kwargs["query"]
    assert {"term": {"org_id": org}} in query["bool"]["must"]
    assert result["backend"] == "elasticsearch"


def test_postgres_statement_filters_org_and_uses_the_indexed_expression():
    """Two-org negative on the Postgres backend (the suite has no Postgres; the
    statement is compiled for it). Also pins the model's GIN index expression to
    the one the query uses, or the planner could not use the index."""
    org = uuid.uuid4()
    stmt, count_stmt = db_search.postgres_statements(org, "romance tropes", ["craft"], "url", 20, 0)
    for s in (stmt, count_stmt):
        compiled = s.compile(dialect=postgresql.dialect())
        sql = str(compiled)
        assert "knowledge_entries.org_id = %(org_id_1)s" in sql
        assert compiled.params["org_id_1"] == org
        assert "knowledge_entries.deleted_at IS NULL" in sql
        assert db_search.FTS_DOCUMENT_SQL in sql
        assert "websearch_to_tsquery" in sql
        assert "&&" in sql  # tag overlap

    # The migration's frozen copy of the index expression must match the model's.
    path = Path(__file__).resolve().parents[2] / "migrations" / "versions" / "043_slot_17.py"
    spec = importlib.util.spec_from_file_location("p15_migration_043", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration._FTS_EXPRESSION == FTS_INDEX_SQL == db_search.FTS_DOCUMENT_SQL


# ═════════════════════════════════════════════════════════════════
# Durable indexing queue
# ═════════════════════════════════════════════════════════════════


async def _outbox(db_session, tenant_ctx, org_id) -> list[KnowledgeIndexOutbox]:
    with tenant_ctx(org_id):
        return list((await db_session.execute(select(KnowledgeIndexOutbox))).scalars().all())


async def test_entry_written_while_es_down_is_indexed_after_recovery(db_session, org_a, tenant_ctx):
    with tenant_ctx(org_a.org_id):
        entry = await KnowledgeService(db_session, search=FakeSearch(up=False)).create_entry(
            org_a.org_id, _entry_payload("Queued", "written during an outage")
        )
        await db_session.commit()
    assert entry.search_index_status == "pending_index"
    rows = await _outbox(db_session, tenant_ctx, org_a.org_id)
    assert [(r.entry_id, r.operation) for r in rows] == [(entry.id, "index")]
    assert "ConnectionError" in (rows[0].last_error or "")

    # A brand-new service instance (as after a restart) finds the work in the DB.
    db_session.expunge_all()
    recovered = FakeSearch(up=True)
    with tenant_ctx(org_a.org_id):
        summary = await KnowledgeService(db_session, search=recovered).reindex_pending()
        await db_session.commit()
    assert summary == {"pending": 1, "succeeded": 1, "failed": 0, "failed_ids": []}
    assert str(entry.id) in recovered.docs
    assert await _outbox(db_session, tenant_ctx, org_a.org_id) == []


async def test_next_search_drains_the_queue_so_queued_entries_are_found(db_session, org_a, tenant_ctx):
    with tenant_ctx(org_a.org_id):
        await KnowledgeService(db_session, search=FakeSearch(up=False)).create_entry(
            org_a.org_id, _entry_payload("Outage note", "lighthouse keeper research")
        )
        await db_session.commit()
        recovered = FakeSearch(up=True)
        result = await KnowledgeService(db_session, search=recovered).full_text_search(org_a.org_id, "lighthouse")
    assert result["backend"] == "elasticsearch"
    assert [h["title"] for h in result["hits"]] == ["Outage note"]
    assert await _outbox(db_session, tenant_ctx, org_a.org_id) == []


async def test_search_uses_the_database_while_the_index_is_behind(db_session, org_a, tenant_ctx):
    """ES is back but a queued retry is backed off: ES would miss the entry, so
    the database (complete) serves until the queue is empty."""
    with tenant_ctx(org_a.org_id):
        svc_down = KnowledgeService(db_session, search=FakeSearch(up=False))
        await svc_down.create_entry(org_a.org_id, _entry_payload("Backed off", "harbour pilot"))
        await svc_down.reindex_pending()  # fails -> next attempt in 30 s
        up = FakeSearch(up=True)
        result = await KnowledgeService(db_session, search=up).full_text_search(org_a.org_id, "harbour")
    assert result["backend"] == "sql_like"
    assert [h["title"] for h in result["hits"]] == ["Backed off"]
    assert up.search_calls == 0


async def test_next_successful_write_drains_the_queue(db_session, org_a, tenant_ctx):
    with tenant_ctx(org_a.org_id):
        first = await KnowledgeService(db_session, search=FakeSearch(up=False)).create_entry(
            org_a.org_id, _entry_payload("First", "x")
        )
        recovered = FakeSearch(up=True)
        await KnowledgeService(db_session, search=recovered).create_entry(org_a.org_id, _entry_payload("Second", "y"))
    assert str(first.id) in recovered.docs
    assert await _outbox(db_session, tenant_ctx, org_a.org_id) == []


async def test_delete_while_es_down_is_queued_and_replayed(db_session, org_a, tenant_ctx):
    with tenant_ctx(org_a.org_id):
        entry = await KnowledgeService(db_session, search=FakeSearch(up=True)).create_entry(
            org_a.org_id, _entry_payload("To delete", "z")
        )
        assert await KnowledgeService(db_session, search=FakeSearch(up=False)).delete_entry(org_a.org_id, entry.id)
        rows = await _outbox(db_session, tenant_ctx, org_a.org_id)
        assert [(r.entry_id, r.operation) for r in rows] == [(entry.id, "delete")]
        recovered = FakeSearch(up=True)
        await KnowledgeService(db_session, search=recovered).reindex_pending()
    assert recovered.deleted == [str(entry.id)]


async def test_update_overwrites_the_queued_operation(db_session, org_a, tenant_ctx):
    with tenant_ctx(org_a.org_id):
        down = KnowledgeService(db_session, search=FakeSearch(up=False))
        entry = await down.create_entry(org_a.org_id, _entry_payload("v1", "a"))
        updated = await down.update_entry(org_a.org_id, entry.id, UpdateEntryRequest(title="v2"))
        assert updated is not None and updated.search_index_status == "pending_index"
        rows = await _outbox(db_session, tenant_ctx, org_a.org_id)
        assert len(rows) == 1  # one row per entry
        recovered = FakeSearch(up=True)
        await KnowledgeService(db_session, search=recovered).reindex_pending()
    assert recovered.docs[str(entry.id)]["title"] == "v2"


async def test_failed_retry_backs_off_and_is_not_retried_immediately(db_session, org_a, tenant_ctx):
    with tenant_ctx(org_a.org_id):
        svc = KnowledgeService(db_session, search=FakeSearch(up=False))
        entry = await svc.create_entry(org_a.org_id, _entry_payload("Stuck", "s"))
        first = await svc.reindex_pending()
        assert first["failed_ids"] == [str(entry.id)]
        (row,) = await _outbox(db_session, tenant_ctx, org_a.org_id)
        assert row.attempts == 1
        due = row.next_attempt_at if row.next_attempt_at.tzinfo else row.next_attempt_at.replace(tzinfo=UTC)
        assert due > datetime.now(UTC) + timedelta(seconds=20)
        second = await svc.reindex_pending()
    assert second["pending"] == 0  # not due yet


async def test_retry_stops_the_batch_at_the_first_es_outage(db_session, org_a, tenant_ctx):
    with tenant_ctx(org_a.org_id):
        down = FakeSearch(up=False)
        svc = KnowledgeService(db_session, search=down)
        for i in range(3):
            await svc.create_entry(org_a.org_id, _entry_payload(f"e{i}", "x"))
        summary = await svc.reindex_pending()
    assert summary["pending"] == 3
    assert summary["failed"] == 1  # the other two were not hammered


async def test_reindex_never_touches_another_orgs_queue(db_session, org_a, org_b, tenant_ctx):
    with tenant_ctx(org_a.org_id):
        a_entry = await KnowledgeService(db_session, search=FakeSearch(up=False)).create_entry(
            org_a.org_id, _entry_payload("A queued", "a")
        )
        await db_session.commit()
    with tenant_ctx(org_b.org_id):
        b_svc = KnowledgeService(db_session, search=FakeSearch(up=True))
        assert await b_svc.get_pending_reindex_ids() == []
        summary = await b_svc.reindex_pending()
    assert summary["pending"] == 0
    with tenant_ctx(org_a.org_id):
        assert await KnowledgeService(db_session, search=FakeSearch()).get_pending_reindex_ids() == [str(a_entry.id)]


def test_reindex_pending_task_drains_and_commits():
    from app.tasks import knowledge_vault as tasks

    session = MagicMock()
    session.commit = AsyncMock()
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=session)
    ctx.__aexit__ = AsyncMock(return_value=False)
    summary = {"pending": 2, "succeeded": 2, "failed": 0, "failed_ids": []}
    search = FakeSearch()
    with (
        patch("app.database.async_session", return_value=ctx),
        patch("app.modules.knowledge_vault.search.KnowledgeSearchService", return_value=search),
        patch.object(KnowledgeService, "reindex_pending", new=AsyncMock(return_value=summary)) as drain,
    ):
        result = tasks.reindex_pending_task.run(limit=7)
    assert result == summary
    drain.assert_awaited_once_with(limit=7)
    session.commit.assert_awaited_once()
