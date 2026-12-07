"""P-24 (T-056): the platform's definition of complete, as one run.

The audit's end-to-end proof, every sentence an assertion:

    Two organisations, A and B, on one deployment. Author A signs up, creates
    a book, drafts three chapters with AI help, and the text survives a
    restart. An EPUB and print PDF are produced, downloadable, and pass KDP
    pre-flight. A royalty CSV is imported once, and importing it again changes
    nothing. An agent runs a launch task under a budget; A presses emergency
    stop and the worker halts within seconds, recorded in an audit entry that
    cannot be edited. A deactivates a team member, and that member's existing
    tokens stop working. Author B sees none of A's data at any point, enforced
    by the platform.

How the run is honest about each step:

* **One deployment.** The real app (``create_app()``) over HTTP (httpx ASGI)
  on a SQLite *file* database. Every request gets its own session from the
  app's own ``get_db`` (``app.database.async_session`` is pointed at the
  file), and so do the Celery task bodies, so concurrent work really is
  concurrent: a writer that holds a transaction open blocks the others,
  exactly the property the emergency stop depends on.
* **Signup and tokens are real**: ``/auth/register``, ``/auth/login``,
  ``/auth/refresh``, the invitation flow; no ``get_current_user`` override.
* **AI help goes through the LLM factory** with a fake provider registered in
  ``factory.DEFAULT_PROVIDER_FACTORIES`` (no network).
* **"Survives a restart"**: the engine is disposed (every connection closed),
  and a new engine, session maker and app instance read the chapters back.
* **"Pass KDP pre-flight"**: the pre-flight inputs are *measured from the
  produced files* (EPUB zip contents; PDF page count, trim box and font
  embedding), then sent to the platform's own ``/publishing/validate``.
* **"Worker halts within seconds"**: the real Celery task body
  (``_execute_agent_task_async``) runs concurrently; the stop is pressed while
  its LLM call is in flight; it must return CANCELLED, without recording the
  output, within ``HALT_SECONDS`` of the stop.
* **"Cannot be edited"**: ORM UPDATE/DELETE of the audit row are refused and
  ``verify_chain`` still passes. On Postgres (``P24_PROOF_PG_URL``, set by CI)
  the second test shows the database trigger refusing raw SQL as well.
* **Author B** probes every A id the run produced, and every list, after each
  phase.

Each phase is a function, so a failure names the sentence that broke.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import os
import re
import time
import uuid
import zipfile
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

import app.database as app_database
from app.config import get_settings
from app.core.audit import verify_chain
from app.core.tenant import tenant_bypass, tenant_context
from app.database import Base
from app.main import create_app
from app.models.platform import AuditLogImmutableError, PlatformAuditLog
from app.modules.llm_orchestration import factory
from app.modules.llm_orchestration.cache import SemanticCache
from app.modules.llm_orchestration.cost_tracker import CostTracker
from app.modules.llm_orchestration.providers.base import BaseLLMProvider, LLMRequest, LLMResponse, LLMStreamChunk
from app.modules.llm_orchestration.router_config import ProviderName
from app.modules.publishing_ops import storage as export_storage
from app.modules.publishing_ops.pdf_generator import effective_print_margins
from app.modules.publishing_ops.schemas import TemplateStyleSettings
from app.tasks import agent_system as agent_tasks

API = get_settings().API_V1_PREFIX
PASSWORD = "Pr00f!Platform"
HALT_SECONDS = 5.0
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "royalty_imports"

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Fakes: an LLM provider (through the factory), export storage, mail
# ---------------------------------------------------------------------------


def _chapter_text(number: int) -> str:
    """A drafted chapter long enough that three of them make a real print book."""
    sentences = [
        f"Mara counted the lighthouse steps again, the way she had on the night of chapter {number}.",
        "The keeper's logbook lay open on the table, its last entry written in a hand she did not know.",
        "Outside, the tide pulled at the rocks and the gulls argued over what the storm had left.",
        "She told herself the light had never failed, and knew as she said it that it had, once.",
    ]
    paragraphs = [" ".join(sentences[(i + j) % 4] for j in range(4)) for i in range(40)]
    return "\n\n".join(paragraphs)


class FakeLLM(BaseLLMProvider):
    """Answers from memory. Records every request. Can hold a call open."""

    def __init__(self) -> None:
        self.requests: list[LLMRequest] = []
        self.reply = "draft"
        # Set by the agent phase: the call signals ``started`` and waits for ``release``.
        self.started: asyncio.Event | None = None
        self.release: asyncio.Event | None = None

    @property
    def provider_name(self) -> str:
        return "anthropic"

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if self.started is not None and self.release is not None:
            self.started.set()
            await self.release.wait()
        return LLMResponse(
            model_id=request.model_id,
            content=self.reply,
            input_tokens=900,
            output_tokens=600,
            total_tokens=1500,
            finish_reason="end_turn",
        )

    async def generate_stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamChunk]:  # pragma: no cover
        raise NotImplementedError
        yield

    async def health_check(self) -> bool:  # pragma: no cover
        return True


class FileExportStorage:
    """Export storage on local disk: ``put`` writes a file, the link resolves to it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        # Flat, short names: the real keys are longer than Windows paths allow.
        return self.root / hashlib.sha256(key.encode()).hexdigest()[:24]

    def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        path.write_bytes(data)
        path.with_suffix(".type").write_text(content_type)

    def download_url(self, key: str, filename: str, expires_in: int = 900) -> str:
        return f"https://downloads.test/{key}?filename={filename}&expires={expires_in}"

    def fetch(self, url: str) -> tuple[bytes, str]:
        """What a browser following the signed link would get."""
        match = re.match(r"https://downloads\.test/([^?]+)\?", url)
        assert match, f"not a link this storage signed: {url}"
        path = self._path(match.group(1))
        return path.read_bytes(), path.with_suffix(".type").read_text()


class Outbox:
    """SendGrid stand-in: keeps what would have been mailed."""

    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []

    def invite_token(self, email: str) -> str:
        html = [m["html"] for m in self.sent if m["to"] == email][-1]
        match = re.search(r"#token=([A-Za-z0-9_\-]+)", html)
        assert match, "invitation link missing from the email"
        return match.group(1)


# ---------------------------------------------------------------------------
# The deployment
# ---------------------------------------------------------------------------


@dataclass
class Deployment:
    db_path: Path
    monkeypatch: pytest.MonkeyPatch
    engine: AsyncEngine | None = None
    sessions: async_sessionmaker[AsyncSession] | None = None
    client: AsyncClient | None = None
    revoked: list[list[str]] = field(default_factory=list)

    async def start(self) -> None:
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.db_path.as_posix()}")
        self.sessions = async_sessionmaker(self.engine, class_=AsyncSession, expire_on_commit=False)
        # The app's own get_db and every task body open sessions from here.
        self.monkeypatch.setattr(app_database, "async_session", self.sessions)
        self.monkeypatch.setattr(agent_tasks, "async_session", self.sessions)
        self.client = AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://deployment.test")

    async def stop(self) -> None:
        if self.client is not None:
            await self.client.aclose()
        if self.engine is not None:
            await self.engine.dispose()  # every connection closed: nothing survives in memory
        self.client = self.engine = self.sessions = None

    async def restart(self) -> None:
        await self.stop()
        await self.start()

    @property
    def http(self) -> AsyncClient:
        assert self.client is not None
        return self.client


@pytest_asyncio.fixture
async def deployment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Deployment]:
    db_path = tmp_path / "deployment.db"
    schema_engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with schema_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await schema_engine.dispose()

    dep = Deployment(db_path=db_path, monkeypatch=monkeypatch)
    await dep.start()
    try:
        yield dep
    finally:
        await dep.stop()


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> FakeLLM:
    """The fake provider, installed where the factory builds providers."""
    provider = FakeLLM()
    monkeypatch.setattr(get_settings(), "ANTHROPIC_API_KEY", "sk-ant-p24-proof")
    monkeypatch.setitem(factory.DEFAULT_PROVIDER_FACTORIES, ProviderName.ANTHROPIC, lambda _key: provider)

    async def _no_redis(self):
        return None

    async def _skip(self, **_kwargs):
        return None

    # Redis-backed caching/usage reporting is not under test; budgets live in the DB.
    monkeypatch.setattr(SemanticCache, "_get_redis", _no_redis)
    monkeypatch.setattr(CostTracker, "_get_redis", _no_redis)
    monkeypatch.setattr(CostTracker, "_persist_to_redis", _skip)
    return provider


@pytest.fixture
def files(tmp_path: Path) -> AsyncIterator[FileExportStorage]:
    storage = FileExportStorage(tmp_path / "exports")
    export_storage.set_export_storage(storage)
    yield storage
    export_storage.set_export_storage(None)


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> Outbox:
    box = Outbox()

    class _Response:
        status_code = 202

    class _SendGrid:
        def __init__(self, api_key: str) -> None:
            pass

        def send(self, message: Any) -> _Response:
            body = message.get()
            box.sent.append({"to": body["personalizations"][0]["to"][0]["email"], "html": body["content"][0]["value"]})
            return _Response()

    monkeypatch.setattr(get_settings(), "SENDGRID_API_KEY", "SG.p24-proof")
    monkeypatch.setattr("app.modules.notifications.email.SendGridAPIClient", _SendGrid)
    return box


@pytest.fixture
def broker(monkeypatch: pytest.MonkeyPatch, celery_eager) -> list[dict[str, Any]]:
    """Celery runs eagerly, except agent tasks: their messages are kept, so the
    test can run the worker body itself, concurrently with the stop."""
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(
        agent_tasks.execute_agent_task,
        "apply_async",
        lambda args=None, kwargs=None, task_id=None, **_o: sent.append({"args": list(args or []), "task_id": task_id}),
    )
    return sent


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


@dataclass
class Author:
    email: str
    org_id: str
    user_id: str
    access: str
    refresh: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access}"}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _sign_up(http: AsyncClient, email: str, org_name: str) -> Author:
    resp = await http.post(
        f"{API}/auth/register",
        json={"email": email, "password": PASSWORD, "name": org_name + " Author", "org_name": org_name},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    return Author(
        email=email,
        org_id=str(body["user"]["org_id"]),
        user_id=str(body["user"]["id"]),
        access=body["tokens"]["access_token"],
        refresh=body["tokens"]["refresh_token"],
    )


async def _log_in(http: AsyncClient, author: Author) -> Author:
    resp = await http.post(f"{API}/auth/login", json={"email": author.email, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    tokens = resp.json()["tokens"]
    author.access, author.refresh = tokens["access_token"], tokens["refresh_token"]
    return author


@dataclass
class Footprint:
    """Every id the run creates in org A, and what B must not see of it."""

    book_id: str = ""
    chapter_ids: list[str] = field(default_factory=list)
    chapter_texts: list[str] = field(default_factory=list)
    export_ids: list[str] = field(default_factory=list)
    agent_id: str = ""
    task_id: str = ""
    member_id: str = ""

    def secrets(self) -> list[str]:
        """Strings that would prove a leak if they showed up in any B response."""
        values = [self.book_id, *self.chapter_ids, *self.export_ids, self.agent_id, self.task_id, self.member_id]
        return [v for v in values if v] + [t[:80] for t in self.chapter_texts]


async def assert_b_sees_nothing_of_a(http: AsyncClient, b: Author, a: Footprint, phase: str) -> None:
    """Author B probes every A id and every list. Nothing of A comes back."""
    by_id = []
    if a.book_id:
        by_id += [
            ("GET", f"{API}/books/{a.book_id}"),
            ("GET", f"{API}/books/{a.book_id}/manuscript"),
            ("GET", f"{API}/books/{a.book_id}/manuscript/chapters"),
            ("PATCH", f"{API}/books/{a.book_id}"),
        ]
        by_id += [("GET", f"{API}/books/{a.book_id}/manuscript/chapters/{c}") for c in a.chapter_ids]
        by_id += [("PUT", f"{API}/books/{a.book_id}/manuscript/chapters/{c}") for c in a.chapter_ids]
    by_id += [("GET", f"{API}/publishing/exports/{e}") for e in a.export_ids]
    by_id += [("GET", f"{API}/publishing/exports/{e}/download") for e in a.export_ids]
    if a.agent_id:
        by_id += [("GET", f"{API}/agents/{a.agent_id}/config"), ("POST", f"{API}/agents/{a.agent_id}/tasks")]
    if a.task_id:
        by_id += [("GET", f"{API}/agents/tasks/{a.task_id}"), ("POST", f"{API}/agents/tasks/{a.task_id}/stop")]
    if a.member_id:
        by_id += [("DELETE", f"{API}/team/members/{a.member_id}")]
    for method, url in by_id:
        body: dict[str, Any] | None = None
        if method in ("PUT", "PATCH"):
            body = {"title": "B was here"}
        elif method == "POST" and url.endswith("/tasks"):
            body = {"task_type": "launch", "instructions": "B runs A's agent"}
        resp = await http.request(method, url, json=body, headers=b.headers)
        assert resp.status_code == 404, f"[{phase}] B {method} {url} -> {resp.status_code} {resp.text[:200]}"

    lists = [
        f"{API}/books",
        f"{API}/manuscripts",
        f"{API}/publishing/exports",
        f"{API}/royalties/records",
        f"{API}/royalties/summary",
        f"{API}/agents",
        f"{API}/agents/budgets/org",
        f"{API}/team/members",
    ]
    for url in lists:
        resp = await http.get(url, headers=b.headers)
        assert resp.status_code == 200, f"[{phase}] B GET {url} -> {resp.status_code} {resp.text[:200]}"
        text = resp.text
        for secret in a.secrets():
            assert secret not in text, f"[{phase}] B GET {url} shows A's data ({secret[:40]!r})"
    royalties = (await http.get(f"{API}/royalties/summary", headers=b.headers)).json()
    assert royalties["has_data"] is False, f"[{phase}] B has royalty data: {royalties}"
    books = (await http.get(f"{API}/books", headers=b.headers)).json()
    assert books == [], f"[{phase}] B lists books: {books}"


# ---------------------------------------------------------------------------
# Measuring the produced files (the pre-flight inputs come from here)
# ---------------------------------------------------------------------------


def measure_epub(data: bytes) -> dict[str, Any]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        assert zf.read("mimetype") == b"application/epub+zip"
        docs = {n: zf.read(n).decode("utf-8", "replace") for n in names if n.endswith((".xhtml", ".html", ".htm"))}
    markup = "\n".join(docs.values())
    return {
        "has_ncx_toc": any(n.endswith(".ncx") for n in names),
        "has_html_toc": any('epub:type="toc"' in d for d in docs.values()),
        "has_javascript": "<script" in markup.lower(),
        "has_external_resources": bool(re.search(r'(?:src|href)="https?://', markup)),
        "file_size_bytes": len(data),
        "text": markup,
    }


_BASE14 = (
    "Times-Roman",
    "Times-Bold",
    "Times-Italic",
    "Times-BoldItalic",
    "Helvetica",
    "Helvetica-Bold",
    "Helvetica-Oblique",
    "Helvetica-BoldOblique",
    "Courier",
    "Courier-Bold",
    "Courier-Oblique",
    "Courier-BoldOblique",
    "Symbol",
    "ZapfDingbats",
)


def measure_pdf(data: bytes) -> dict[str, Any]:
    assert data.startswith(b"%PDF-")
    page_count = len(re.findall(rb"/Type\s*/Page(?![a-z])", data))
    boxes = set(re.findall(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", data))
    assert len(boxes) == 1, f"pages of different sizes: {boxes}"
    width_pt, height_pt = (float(v) for v in next(iter(boxes)))
    base_fonts = {f.decode() for f in re.findall(rb"/BaseFont\s*/([A-Za-z0-9+\-]+)", data)}
    unembedded = sorted(f for f in base_fonts if f in _BASE14)
    return {
        "page_count": page_count,
        "trim": (round(width_pt / 72, 3), round(height_pt / 72, 3)),
        "fonts": sorted(base_fonts),
        # Every font a FontFile carries, none of the base-14 fonts a reader must supply.
        "fonts_embedded": bool(base_fonts) and not unembedded and b"/FontFile" in data,
    }


# ---------------------------------------------------------------------------
# The proof
# ---------------------------------------------------------------------------


async def phase_sign_up_and_draft(dep: Deployment, llm: FakeLLM, a: Author, fp: Footprint) -> None:
    """Author A creates a book and drafts three chapters with AI help."""
    http = dep.http
    book = await http.post(
        f"{API}/books",
        json={"title": "The Keeper's Logbook", "genre": "mystery", "format": "print", "target_word_count": 60000},
        headers=a.headers,
    )
    assert book.status_code == 201, book.text
    fp.book_id = book.json()["id"]

    for number in (1, 2, 3):
        chapter = await http.post(
            f"{API}/books/{fp.book_id}/manuscript/chapters",
            json={"title": f"Chapter {number}", "content": "", "order": number},
            headers=a.headers,
        )
        assert chapter.status_code == 201, chapter.text
        chapter_id = chapter.json()["id"]

        llm.reply = _chapter_text(number)
        before = len(llm.requests)
        drafted = await http.post(
            f"{API}/writing/generate",
            json={
                "manuscript_id": fp.book_id,
                "chapter_id": chapter_id,
                "action": "write",
                "instruction": f"Draft chapter {number}: Mara finds the keeper's logbook.",
            },
            headers=a.headers,
        )
        assert drafted.status_code == 200, drafted.text
        # The AI help really went through the provider the factory built.
        assert len(llm.requests) == before + 1
        assert f"Draft chapter {number}" in llm.requests[-1].prompt
        text = drafted.json()["content"]
        assert text == _chapter_text(number)

        saved = await http.put(
            f"{API}/books/{fp.book_id}/manuscript/chapters/{chapter_id}", json={"content": text}, headers=a.headers
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["word_count"] == len(text.split())
        fp.chapter_ids.append(chapter_id)
        fp.chapter_texts.append(text)


async def phase_restart(dep: Deployment, a: Author, fp: Footprint) -> None:
    """The text survives a restart: new engine, new sessions, new app instance."""
    await dep.restart()
    http = dep.http
    # The existing access token still works after the restart (its session row survived) ...
    chapters = await http.get(f"{API}/books/{fp.book_id}/manuscript/chapters", headers=a.headers)
    assert chapters.status_code == 200, chapters.text
    by_id = {c["id"]: c for c in chapters.json()}
    assert list(by_id) == fp.chapter_ids
    for chapter_id, text in zip(fp.chapter_ids, fp.chapter_texts, strict=True):
        one = await http.get(f"{API}/books/{fp.book_id}/manuscript/chapters/{chapter_id}", headers=a.headers)
        assert one.json()["content"] == text
    # ... and so does signing in again.
    await _log_in(http, a)
    assert (await http.get(f"{API}/books/{fp.book_id}", headers=a.headers)).json()["title"] == "The Keeper's Logbook"


async def phase_exports(dep: Deployment, files: FileExportStorage, a: Author, fp: Footprint) -> None:
    """An EPUB and a print PDF are produced, downloadable, and pass KDP pre-flight."""
    http = dep.http
    chapters = (await http.get(f"{API}/books/{fp.book_id}/manuscript/chapters", headers=a.headers)).json()
    payload = {
        "book_id": fp.book_id,
        "chapters": [{"title": c["title"], "content": c["content"], "order": c["order"]} for c in chapters],
        "trim_size": "6x9",
    }
    produced: dict[str, bytes] = {}
    for fmt, mime in (("epub", "application/epub+zip"), ("pdf", "application/pdf")):
        resp = await http.post(f"{API}/publishing/export/{fmt}", json={**payload, "format": fmt}, headers=a.headers)
        assert resp.status_code == 201, resp.text
        job = resp.json()
        assert job["status"] == "completed", job
        fp.export_ids.append(job["id"])

        link = await http.get(f"{API}/publishing/exports/{job['id']}/download", headers=a.headers)
        assert link.status_code == 200, link.text
        data, content_type = files.fetch(link.json()["download_url"])
        assert content_type == mime
        assert len(data) == job["file_size_bytes"]
        produced[fmt] = data

    epub = measure_epub(produced["epub"])
    for text in fp.chapter_texts:  # the book's own words are in it
        assert text.split("\n\n")[0][:60] in epub["text"]
    pdf = measure_pdf(produced["pdf"])
    assert pdf["trim"] == (6.0, 9.0)

    style = TemplateStyleSettings()  # the default template the export used
    margins = effective_print_margins(style)
    preflight = await http.post(
        f"{API}/publishing/validate",
        json={
            "print_validation": {
                "trim_size": "6x9",
                "page_count": pdf["page_count"],
                "paper_type": "white",
                "inside_margin": margins["inner"],
                "outside_margin": margins["outer"],
                "top_margin": margins["top"],
                "bottom_margin": margins["bottom"],
                "fonts_embedded": pdf["fonts_embedded"],
            },
            "ebook_validation": {k: epub[k] for k in epub if k != "text"},
            "compliance_scan": {
                "title": "The Keeper's Logbook",
                "description": "A lighthouse keeper's daughter finds the logbook nobody admits to writing.",
                "keywords": ["lighthouse mystery", "cozy mystery"],
                "content_sample": fp.chapter_texts[0][:2000],
            },
        },
        headers=a.headers,
    )
    assert preflight.status_code == 200, preflight.text
    result = preflight.json()
    errors = [i for r in result["results"] for i in r["issues"] if i["severity"] == "error"]
    assert errors == [], f"KDP pre-flight errors (measured: {pdf} / epub toc {epub['has_ncx_toc']}): {errors}"
    assert result["total_errors"] == 0
    assert result["overall_status"] in ("passed", "warning"), result


async def phase_royalties(dep: Deployment, a: Author) -> None:
    """A royalty CSV is imported once, and importing it again changes nothing."""
    http = dep.http
    csv_text = (FIXTURES / "kdp_sample.csv").read_text(encoding="utf-8")
    first = await http.post(
        f"{API}/royalties/import", json={"platform": "kdp", "csv_text": csv_text}, headers=a.headers
    )
    assert first.status_code == 200, first.text
    created = first.json()["records_created"]
    assert created > 0
    summary = (await http.get(f"{API}/royalties/summary", headers=a.headers)).json()
    records = (await http.get(f"{API}/royalties/records", headers=a.headers)).json()

    again = await http.post(
        f"{API}/royalties/import",
        json={"platform": "kdp", "csv_text": base64.b64encode(csv_text.encode()).decode()},
        headers=a.headers,
    )
    assert again.status_code == 200, again.text
    body = again.json()
    assert (body["records_created"], body["records_updated"], body["records_unchanged"]) == (0, 0, created)
    assert (await http.get(f"{API}/royalties/summary", headers=a.headers)).json() == summary
    assert (await http.get(f"{API}/royalties/records", headers=a.headers)).json() == records


async def phase_agent_stop(
    dep: Deployment, llm: FakeLLM, broker: list[dict[str, Any]], a: Author, fp: Footprint
) -> None:
    """An agent runs a launch task under a budget; emergency stop halts the worker
    within seconds, recorded in an audit entry that cannot be edited."""
    http = dep.http
    budget_limit = 5.0
    put = await http.put(
        f"{API}/agents/budgets/org",
        json={"monthly_usd_limit": budget_limit, "per_task_usd_limit": 1.0},
        headers=a.headers,
    )
    assert put.status_code == 200, put.text

    agent = await http.post(
        f"{API}/agents",
        json={
            "name": "Launch planner",
            "description": "Plans a book's launch week.",
            "category": "marketing",
            "system_prompt": "You plan book launches.",
            "task_types": [{"id": "launch", "name": "Launch plan"}],
            "max_tokens": 2000,
            "default_execution_mode": "draft",
        },
        headers=a.headers,
    )
    assert agent.status_code == 201, agent.text
    fp.agent_id = agent.json()["id"]

    created = await http.post(
        f"{API}/agents/{fp.agent_id}/tasks",
        json={"task_type": "launch", "instructions": "Plan the launch week for The Keeper's Logbook."},
        headers=a.headers,
    )
    assert created.status_code == 201, created.text
    fp.task_id = created.json()["task_id"]
    assert created.json()["status"] == "pending"
    [message] = broker
    assert message["args"][0] == fp.task_id

    # The worker picks the message up: the real task body, running concurrently.
    llm.reply = "Day 1: newsletter. Day 2: ARC reviews. Day 3: price promotion."
    llm.started, llm.release = asyncio.Event(), asyncio.Event()
    calls_before = len(llm.requests)
    # The worker runs in the org's tenant context, as OrgScopedTask gives it
    # (agent_tasks is a tenant table since Q-01). create_task copies it.
    with tenant_context(a.org_id):
        worker = asyncio.create_task(agent_tasks._execute_agent_task_async(fp.task_id, "owner", a.org_id))
    await asyncio.wait_for(llm.started.wait(), timeout=HALT_SECONDS)  # the LLM call is in flight
    running = (await http.get(f"{API}/agents/tasks/{fp.task_id}", headers=a.headers)).json()
    assert running["status"] == "running", running

    # Under the budget: the task passed the budget check to get here.
    budget = (await http.get(f"{API}/agents/budgets/org", headers=a.headers)).json()
    assert budget["monthly_usd_limit"] == budget_limit
    assert budget["spent_usd_this_month"] <= budget_limit

    pressed = time.monotonic()
    stop = await asyncio.wait_for(http.post(f"{API}/agents/emergency-stop", headers=a.headers), timeout=HALT_SECONDS)
    assert stop.status_code == 200, stop.text
    assert stop.json()["tasks_cancelled"] == 1
    assert dep.revoked == [[message["task_id"]]]

    llm.release.set()  # the provider answers after the stop
    outcome = await asyncio.wait_for(worker, timeout=HALT_SECONDS)
    halted_after = time.monotonic() - pressed
    llm.started = llm.release = None
    assert halted_after < HALT_SECONDS
    assert outcome["status"] == "cancelled", outcome
    assert len(llm.requests) == calls_before + 1  # one call was in flight; nothing after it

    task = (await http.get(f"{API}/agents/tasks/{fp.task_id}", headers=a.headers)).json()
    assert task["status"] == "cancelled"
    assert not task.get("output_data"), task  # the late answer was not recorded as a result
    budget = (await http.get(f"{API}/agents/budgets/org", headers=a.headers)).json()
    assert budget["spent_usd_this_month"] <= budget_limit
    # The switch stays on: no new agent work until an owner/admin resumes.
    refused = await http.post(
        f"{API}/agents/{fp.agent_id}/tasks", json={"task_type": "launch", "instructions": "again"}, headers=a.headers
    )
    assert refused.status_code == 409, refused.text

    # The audit entry: present, chained, and not editable.
    assert dep.sessions is not None
    async with dep.sessions() as db:
        with tenant_bypass("p24 proof: read the audit chain"):
            rows = (
                (
                    await db.execute(
                        select(PlatformAuditLog).where(
                            PlatformAuditLog.action == "agents.emergency_stop",
                            PlatformAuditLog.org_id == uuid.UUID(a.org_id),
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(rows) == 1
            entry = rows[0]
            entry_id = entry.id
            assert str(entry.actor_user_id) == a.user_id
            assert entry.metadata_["tasks_cancelled"] == 1

            entry.metadata_ = {"tasks_cancelled": 0}
            with pytest.raises(AuditLogImmutableError):
                await db.flush()
            await db.rollback()
            with pytest.raises(AuditLogImmutableError):
                await db.execute(
                    update(PlatformAuditLog).where(PlatformAuditLog.id == entry_id).values(action="agents.nothing")
                )
            with pytest.raises(AuditLogImmutableError):
                await db.execute(delete(PlatformAuditLog).where(PlatformAuditLog.id == entry_id))
            await db.rollback()
            chain = await verify_chain(db)
    assert chain.ok, chain
    assert chain.rows_checked >= 1


async def phase_deactivate_member(dep: Deployment, outbox: Outbox, a: Author, fp: Footprint) -> None:
    """A deactivates a team member, and that member's existing tokens stop working."""
    http = dep.http
    invited = await http.post(
        f"{API}/team/invitations", json={"email": "editor@keeperpress.com", "role": "editor"}, headers=a.headers
    )
    assert invited.status_code == 201, invited.text
    joined = await http.post(
        f"{API}/team/invitations/accept-new",
        json={"token": outbox.invite_token("editor@keeperpress.com"), "name": "Ed Itor", "password": PASSWORD},
    )
    assert joined.status_code == 201, joined.text
    member = joined.json()
    fp.member_id = str(member["user"]["id"])
    access, refresh = member["tokens"]["access_token"], member["tokens"]["refresh_token"]

    # The member works in A's org with those tokens.
    assert (await http.get(f"{API}/books/{fp.book_id}", headers=_bearer(access))).status_code == 200
    refreshed = await http.post(f"{API}/auth/refresh", json={"refresh_token": refresh})
    assert refreshed.status_code == 200, refreshed.text
    access2 = refreshed.json()["access_token"]
    assert (await http.get(f"{API}/users/me", headers=_bearer(access2))).status_code == 200

    removed = await http.delete(f"{API}/team/members/{fp.member_id}", headers=a.headers)
    assert removed.status_code == 200, removed.text
    assert removed.json()["sessions_revoked"] >= 1

    # Every token the member already held is dead, on the very next request.
    for token in (access, access2):
        assert (await http.get(f"{API}/users/me", headers=_bearer(token))).status_code == 401
        assert (await http.get(f"{API}/books/{fp.book_id}", headers=_bearer(token))).status_code == 401
    assert (await http.post(f"{API}/auth/refresh", json={"refresh_token": refresh})).status_code == 401
    members = (await http.get(f"{API}/team/members", headers=a.headers)).json()["members"]
    assert fp.member_id not in {str(m["user_id"]) for m in members}


async def test_platform_end_to_end_proof(
    deployment: Deployment,
    llm: FakeLLM,
    files: FileExportStorage,
    outbox: Outbox,
    broker: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(agent_tasks, "revoke_celery_tasks", lambda ids: deployment.revoked.append(list(ids)))
    http = deployment.http
    fp = Footprint()

    # Two organisations on one deployment, each signed up through the API.
    a = await _sign_up(http, "author@keeperpress.com", "Keeper Press")
    b = await _sign_up(http, "author@otherhouse.com", "Other House")
    assert a.org_id != b.org_id
    await assert_b_sees_nothing_of_a(http, b, fp, "after sign-up")

    await phase_sign_up_and_draft(deployment, llm, a, fp)
    await assert_b_sees_nothing_of_a(http, b, fp, "after drafting")

    await phase_restart(deployment, a, fp)
    http = deployment.http
    b = await _log_in(http, b)
    await assert_b_sees_nothing_of_a(http, b, fp, "after restart")

    await phase_exports(deployment, files, a, fp)
    await assert_b_sees_nothing_of_a(http, b, fp, "after exports")

    await phase_royalties(deployment, a)
    await assert_b_sees_nothing_of_a(http, b, fp, "after royalties")

    await phase_agent_stop(deployment, llm, broker, a, fp)
    await assert_b_sees_nothing_of_a(http, b, fp, "after emergency stop")
    # B's own agents are not stopped by A's switch.
    b_status = await http.get(f"{API}/agents/emergency-stop", headers=b.headers)
    assert b_status.status_code == 200, b_status.text
    assert b_status.json()["emergency_stop_active"] is False

    await phase_deactivate_member(deployment, outbox, a, fp)
    await assert_b_sees_nothing_of_a(http, b, fp, "after deactivation")


# ---------------------------------------------------------------------------
# "Cannot be edited" at the database, not only in the ORM (Postgres)
# ---------------------------------------------------------------------------

PG_URL = os.environ.get("P24_PROOF_PG_URL", "")


async def test_audit_entry_cannot_be_edited_even_with_raw_sql_on_postgres() -> None:
    """On Postgres migrated to head, an audit entry written by the real
    ``record_audit`` cannot be changed or removed even with raw SQL (the
    migration's trigger), and ``verify_chain`` still passes afterwards.

    CI's Backend Tests job migrates its Postgres service to head and sets
    ``P24_PROOF_PG_URL``; there this must run (it fails, not skips, if the
    variable is missing). Locally it is skipped without it.
    """
    if not PG_URL:
        if os.environ.get("CI"):
            pytest.fail("P24_PROOF_PG_URL is not set in CI: the audit trigger proof did not run")
        pytest.skip("P24_PROOF_PG_URL not set (CI sets it); the ORM refusal is covered by the main proof")

    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from app.core.audit import record_audit

    engine = create_async_engine(PG_URL)
    org = uuid.uuid4()
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            entry = await record_audit(
                db,
                actor_user_id=uuid.uuid4(),
                org_id=org,
                action="agents.emergency_stop",
                target_type="organization",
                target_id=org,
                metadata={"tasks_cancelled": 1},
            )
            await db.commit()
            entry_id = entry.id

        async with engine.connect() as conn:
            for statement in (
                "UPDATE platform_audit_log SET metadata = '{}'::jsonb WHERE id = :id",
                "DELETE FROM platform_audit_log WHERE id = :id",
                "TRUNCATE platform_audit_log",
            ):
                with pytest.raises(DBAPIError, match="append-only"):
                    async with conn.begin():
                        await conn.execute(text(statement), {"id": entry_id})

        async with AsyncSession(engine) as db:
            row = (await db.execute(select(PlatformAuditLog).where(PlatformAuditLog.id == entry_id))).scalar_one()
            assert row.metadata_ == {"tasks_cancelled": 1}
            chain = await verify_chain(db)
        assert chain.ok, chain
    finally:
        await engine.dispose()
