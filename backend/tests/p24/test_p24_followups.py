"""P-24A: the shared backend follow-ups (coord-followups.md).

Each test fails on main (a996fe99):

* CORS did not expose Content-Disposition or the bulk-export counts, so the
  browser could read neither the download's filename nor what was skipped.
* /api/v1/ws/audiobook/{id} was served by a generic realtime handler mounted
  first (relaying nothing the audiobook tasks publish), and the audiobook
  socket subscribed to ``audiobook:progress:<id>`` while the tasks publish on
  ``audiobook:<id>:events``.
* Lulu credentials were read from os.environ only; config.py had no setting.
* ai_writing.create_book never marked the project it created, and
  delete_book left that project behind.
* An unknown email in ``auth.login_failed`` was an unsalted SHA-256: anyone
  can hash a guessed address and compare.
* The EPUB had no NCX (``spine toc`` pointed at the nav document) and the
  print PDF used the non-embedded base-14 fonts: KDP rejects both.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.routing import APIWebSocketRoute
from sqlalchemy import select

from app.config import Settings, get_settings
from app.main import create_app
from app.models.project import Project, ProjectType
from app.modules.ai_writing import service as writing
from app.modules.ai_writing.schemas import BookCreateRequest
from app.modules.audiobook import websocket as audiobook_ws
from app.modules.auth.service import unknown_email_digest
from app.modules.projects.service import AUTO_CREATED_KEY
from app.modules.proof_orders.vendors.lulu import SANDBOX_BASE_URL, LuluVendor
from app.modules.publishing_ops.epub_generator import generate_epub
from app.modules.publishing_ops.pdf_generator import EMBEDDED_FONT_FAMILY, generate_pdf_bytes
from app.modules.publishing_ops.schemas import ChapterInput, ExportFormat, ExportRequest

API = get_settings().API_V1_PREFIX


# ---------------------------------------------------------------------------
# main.py: CORS exposes download and bulk-export headers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cors_exposes_content_disposition_and_bulk_headers(client):
    resp = await client.get("/health", headers={"Origin": "http://localhost:3000"})
    exposed = {h.strip().lower() for h in resp.headers.get("access-control-expose-headers", "").split(",")}
    assert {"content-disposition", "x-bulk-exported", "x-bulk-failed", "x-bulk-failed-ids"} <= exposed
    assert "x-request-id" in exposed  # the existing ones stay


# ---------------------------------------------------------------------------
# main.py: the audiobook socket is the one that serves its path
# ---------------------------------------------------------------------------


def _socket_routes(routes, prefix: str = ""):
    """Websocket routes in mount order (the first match serves the request)."""
    for r in routes:
        if isinstance(r, APIWebSocketRoute):
            yield prefix + r.path, r.endpoint
        elif hasattr(r, "original_router"):
            yield from _socket_routes(r.original_router.routes, prefix + r.include_context.prefix)


def test_audiobook_socket_path_is_served_by_the_audiobook_relay():
    path = f"{API}/ws/audiobook/{{project_id}}"
    endpoints = [endpoint for p, endpoint in _socket_routes(create_app().router.routes) if p == path]
    assert endpoints == [audiobook_ws.audiobook_progress_ws]


def test_audiobook_tasks_publish_on_the_channel_the_socket_subscribes_to(monkeypatch):
    published: list[tuple[str, dict[str, Any]]] = []

    class _Redis:
        def publish(self, channel: str, message: str) -> None:
            published.append((channel, json.loads(message)))

        def close(self) -> None:
            pass

    import redis

    from app.tasks import audiobook_tasks

    monkeypatch.setattr(redis, "from_url", lambda *_a, **_k: _Redis())
    audiobook_tasks._publish_event("proj-1", "mastering_complete", {"master_audio_url": "x"})
    assert published == [
        (audiobook_ws.progress_channel("proj-1"), {"type": "mastering_complete", "master_audio_url": "x"})
    ]


# ---------------------------------------------------------------------------
# config.py: Lulu settings
# ---------------------------------------------------------------------------


def test_lulu_settings_exist_with_safe_defaults(monkeypatch):
    for name in ("LULU_CLIENT_KEY", "LULU_CLIENT_SECRET", "LULU_API_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings()
    assert settings.LULU_CLIENT_KEY == "" and settings.LULU_CLIENT_SECRET == ""
    assert settings.LULU_API_BASE_URL == SANDBOX_BASE_URL  # sandbox unless production is chosen


def test_lulu_adapter_reads_its_credentials_from_settings(monkeypatch):
    monkeypatch.setenv("LULU_CLIENT_KEY", "key-from-settings")
    monkeypatch.setenv("LULU_CLIENT_SECRET", "secret-from-settings")
    monkeypatch.setenv("LULU_API_BASE_URL", "https://api.lulu.com")
    vendor = LuluVendor.from_env()
    assert (vendor.client_key, vendor.client_secret, vendor.base_url) == (
        "key-from-settings",
        "secret-from-settings",
        "https://api.lulu.com",
    )


# ---------------------------------------------------------------------------
# ai_writing -> projects hooks
# ---------------------------------------------------------------------------


async def _project(db, project_id) -> Project:
    stmt = select(Project).where(Project.id == project_id).execution_options(populate_existing=True)
    return (await db.execute(stmt)).scalar_one()


@pytest.mark.asyncio
async def test_book_without_a_project_gets_a_marked_project_that_goes_with_it(db_session, org_a, tenant_ctx):
    with tenant_ctx(org_a.org_id):
        entry = await writing.create_book(db_session, org_a.org_id, BookCreateRequest(title="Solo"))
        await db_session.commit()
        book = await writing.require_book(db_session, org_a.org_id, entry["id"])
        project = await _project(db_session, book.project_id)
        assert project.settings[AUTO_CREATED_KEY] == str(entry["id"])

        await writing.delete_book(db_session, org_a.org_id, entry["id"])
        await db_session.commit()
        assert (await _project(db_session, book.project_id)).deleted_at is not None


@pytest.mark.asyncio
async def test_book_in_an_authors_project_leaves_the_project_alone(db_session, org_a, tenant_ctx):
    with tenant_ctx(org_a.org_id):
        # Made on /projects/new a while before its first book (projects' own
        # heuristic treats a project born with its book as auto-created).
        project = Project(
            id=uuid.uuid4(),
            org_id=org_a.org_id,
            title="My series",
            type=ProjectType.BOOK,
            created_at=datetime.now(UTC) - timedelta(hours=1),
        )
        db_session.add(project)
        await db_session.commit()
        entry = await writing.create_book(
            db_session, org_a.org_id, BookCreateRequest(title="Book one", project_id=project.id)
        )
        await db_session.commit()
        assert AUTO_CREATED_KEY not in ((await _project(db_session, project.id)).settings or {})

        await writing.delete_book(db_session, org_a.org_id, entry["id"])
        await db_session.commit()
        assert (await _project(db_session, project.id)).deleted_at is None


# ---------------------------------------------------------------------------
# auth.login_failed: keyed digest of an unknown email
# ---------------------------------------------------------------------------


def test_unknown_email_digest_is_keyed_not_a_plain_hash(monkeypatch):
    email = "  Someone@Example.com "
    plain = hashlib.sha256(email.strip().lower().encode()).hexdigest()
    digest = unknown_email_digest(email)
    assert len(digest) == 64 and digest != plain
    assert unknown_email_digest("someone@example.com") == digest  # normalised: probing stays linkable
    monkeypatch.setattr(get_settings(), "SECRET_KEY", "another-deployment-secret")
    assert unknown_email_digest(email) != digest  # without the secret a guess cannot be tested


# ---------------------------------------------------------------------------
# Exports KDP accepts: NCX in the EPUB, embedded fonts in the PDF
# ---------------------------------------------------------------------------


def _request(fmt: ExportFormat) -> ExportRequest:
    return ExportRequest(
        book_id=uuid.uuid4(),
        format=fmt,
        chapters=[
            ChapterInput(title="One & Only", content="It began.\n\nIt went on.", order=1),
            ChapterInput(title="Two", content="It ended.", order=2),
        ],
    )


def test_epub_has_an_ncx_that_the_spine_names():
    data = generate_epub(_request(ExportFormat.EPUB), title="A Book", authors=["A. Writer"])
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        opf = zf.read("OEBPS/content.opf").decode()
        ncx = zf.read("OEBPS/toc.ncx").decode()
    assert '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>' in opf
    assert '<spine toc="ncx">' in opf
    assert re.findall(r'<content src="([^"]+)"/>', ncx) == ["chapters/chapter1.xhtml", "chapters/chapter2.xhtml"]
    assert "<text>One &amp; Only</text>" in ncx
    match = re.search(r'name="dtb:uid" content="([^"]+)"', ncx)
    assert match and match.group(1) in opf  # the NCX belongs to this book


def test_print_pdf_embeds_every_font():
    data = generate_pdf_bytes(_request(ExportFormat.PDF), title="A Book", authors=["A. Writer"])
    base_fonts = set(re.findall(rb"/BaseFont\s*/([A-Za-z0-9+\-]+)", data))
    assert base_fonts, "no fonts found"
    assert not {b"Times-Roman", b"Times-Bold", b"Helvetica", b"Helvetica-Bold", b"Courier"} & base_fonts
    assert b"/FontFile2" in data  # TrueType program embedded
    assert EMBEDDED_FONT_FAMILY == "SPFVera"


# ---------------------------------------------------------------------------
# CodeQL #12 (py/stack-trace-exposure): provider exception text never reaches
# the client, in the 502 or in an SSE error event
# ---------------------------------------------------------------------------

_SECRET_DETAIL = "POST https://internal.llm-gateway/v1 key=sk-live-123 trace=abc"


@pytest.mark.asyncio
async def test_provider_failure_text_is_not_sent_to_the_client(monkeypatch):
    from app.modules.ai_writing import generator
    from app.modules.ai_writing.schemas import ActionGenerateRequest, WritingAction
    from app.modules.llm_orchestration import factory
    from app.modules.llm_orchestration.router_config import ProviderName

    class _Boom:
        provider_name = "anthropic"

        async def generate(self, request):
            raise ConnectionError(_SECRET_DETAIL)

        async def generate_stream(self, request):
            raise ConnectionError(_SECRET_DETAIL)
            yield  # pragma: no cover

    monkeypatch.setattr(generator, "_sdk_installed", lambda name: True)
    monkeypatch.setattr(generator.settings, "ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setitem(factory.DEFAULT_PROVIDER_FACTORIES, ProviderName.ANTHROPIC, lambda key: _Boom())

    with pytest.raises(generator.LLMProviderError) as info:
        await generator._call_llm([{"role": "user", "content": "hi"}], "auto")
    assert info.value.status_code == 502
    assert "sk-live" not in info.value.message and "internal.llm-gateway" not in info.value.message
    assert "could not be reached" in info.value.message

    request = ActionGenerateRequest(action=WritingAction("write"), project_id=uuid.uuid4(), instruction="x")
    events = [e async for e in generator.action_generate_stream(request)]
    errors = [e for e in events if '"error"' in e]
    assert errors, events
    assert all("sk-live" not in e and "internal.llm-gateway" not in e for e in events)


def test_client_error_text_keeps_app_exception_messages():
    from app.core.exceptions import AppException
    from app.modules.ai_writing.generator import client_error_text

    assert client_error_text(AppException(status_code=503, code="X", message="Set ANTHROPIC_API_KEY.")) == (
        "Set ANTHROPIC_API_KEY."
    )
    assert _SECRET_DETAIL not in client_error_text(ValueError(_SECRET_DETAIL))
    assert "timed out" in client_error_text(TimeoutError(_SECRET_DETAIL))
