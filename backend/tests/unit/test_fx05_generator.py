"""FX-05: the AI writing generator resolves its LLM provider on use.

generator.py raised RuntimeError at import time when neither the anthropic nor
the openai SDK was installed. Every ai_writing route imports it, so a missing
SDK took the whole Writing Studio down, CRUD included.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.modules.ai_writing import generator

BACKEND = Path(__file__).resolve().parents[2]


def test_module_imports_with_no_llm_sdk_installed():
    # A fresh interpreter, so blocking the SDKs cannot leak into this process.
    # sys.modules[name] = None makes `import name` raise ImportError.
    # Only the generator is imported: the rest of the app still imports the
    # anthropic SDK through app.models -> agent_system -> llm_orchestration,
    # which is outside this package (noted in the FX-05 PR).
    script = (
        "import sys\n"
        "sys.modules['anthropic'] = None\n"
        "sys.modules['openai'] = None\n"
        "from app.modules.ai_writing import generator\n"
        "assert generator.get_llm_provider() is None\n"
        "try:\n"
        "    generator.ensure_llm_available()\n"
        "except generator.LLMUnavailableError as exc:\n"
        "    assert exc.status_code == 503\n"
        "    print('LAZY_OK')\n"
    )
    env = {**os.environ, "DATABASE_URL": "sqlite+aiosqlite:///:memory:", "ANTHROPIC_API_KEY": "sk-test"}
    proc = subprocess.run(  # noqa: S603 -- fixed argv: this interpreter and a literal script
        [sys.executable, "-c", script],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert "LAZY_OK" in proc.stdout


def test_placeholder_keys_mean_no_provider(monkeypatch):
    monkeypatch.setattr(generator.settings, "ANTHROPIC_API_KEY", "YOUR_ANTHROPIC_API_KEY_HERE")
    monkeypatch.setattr(generator.settings, "OPENAI_API_KEY", "")
    assert generator.get_llm_provider() is None
    with pytest.raises(generator.LLMUnavailableError) as info:
        generator.ensure_llm_available()
    assert info.value.status_code == 503
    assert "ANTHROPIC_API_KEY" in info.value.message


def test_a_real_key_with_an_installed_sdk_selects_that_provider(monkeypatch):
    monkeypatch.setattr(generator, "_sdk_installed", lambda name: True)
    monkeypatch.setattr(generator.settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(generator.settings, "OPENAI_API_KEY", "sk-real-looking")
    assert generator.get_llm_provider() == "openai"
    monkeypatch.setattr(generator.settings, "ANTHROPIC_API_KEY", "sk-ant-real-looking")
    assert generator.get_llm_provider() == "anthropic"


@pytest.mark.asyncio
async def test_call_llm_raises_instead_of_returning_error_text(monkeypatch):
    monkeypatch.setattr(generator.settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(generator.settings, "OPENAI_API_KEY", "")
    with pytest.raises(generator.LLMUnavailableError):
        await generator._call_llm([{"role": "user", "content": "hi"}], "auto")

    # P-21: the provider now comes from the orchestration factory, so the
    # failure is injected there instead of into the removed _anthropic_call.
    from app.modules.llm_orchestration import factory
    from app.modules.llm_orchestration.router_config import ProviderName

    class _BoomProvider:
        provider_name = "anthropic"

        async def generate(self, request):
            raise ConnectionError("network down")

    monkeypatch.setattr(generator, "_sdk_installed", lambda name: True)
    monkeypatch.setattr(generator.settings, "ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setitem(factory.DEFAULT_PROVIDER_FACTORIES, ProviderName.ANTHROPIC, lambda key: _BoomProvider())
    with pytest.raises(generator.LLMProviderError) as info:
        await generator._call_llm([{"role": "user", "content": "hi"}], "auto")
    assert info.value.status_code == 502


@pytest.mark.asyncio
async def test_stream_reports_unavailable_provider_as_an_error_event(monkeypatch):
    from app.modules.ai_writing.schemas import GenerateRequest

    monkeypatch.setattr(generator.settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(generator.settings, "OPENAI_API_KEY", "")
    request = GenerateRequest(
        generation_type="blurb", project_id="00000000-0000-0000-0000-000000000001", instructions="x"
    )
    events = [e async for e in generator.generate_stream(request)]
    assert len(events) == 1
    assert events[0].startswith("event: error")
    assert "LLM provider" in events[0]


def test_count_words_ignores_markup():
    from app.modules.ai_writing.service import count_words

    assert count_words("<p>Hello</p><p>world</p>") == 2
    assert count_words('<p class="lead">one two</p>') == 2
    assert count_words("") == 0
    assert count_words(None) == 0
    assert (
        count_words({"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "a b c"}]}]})
        == 3
    )
