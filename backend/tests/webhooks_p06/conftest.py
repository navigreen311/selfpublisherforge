"""Fixtures for the P-06 webhook tests.

* ``dns`` -- replaces safe_fetch's resolver: test hostnames resolve to fixed
  addresses (public by default), so no test touches real DNS and the SSRF
  guard can be exercised by pointing a name at a private address.
* ``receiver`` -- a respx-mocked receiver. safe_fetch pins the connection to
  the checked IP, so the mocked URL is the IP form; the original host goes in
  the Host header (asserted in the tests).
"""

from __future__ import annotations

import pytest
import respx

PUBLIC_IP = "93.184.215.14"
RECEIVER_HOST = "hooks.example.com"
RECEIVER_URL = f"https://{RECEIVER_HOST}/spf"
PINNED_URL = f"https://{PUBLIC_IP}/spf"


@pytest.fixture
def dns(monkeypatch):
    table: dict[str, list[str]] = {
        RECEIVER_HOST: [PUBLIC_IP],
        "other.example.com": ["93.184.215.15"],
        "metadata.example.com": ["169.254.169.254"],
        "internal.example.com": ["10.0.0.5"],
    }

    async def fake_resolve(host: str, port: int) -> list[str]:
        if host not in table:
            raise OSError(f"test DNS has no entry for {host}")
        return list(table[host])

    monkeypatch.setattr("app.core.safe_fetch._resolve", fake_resolve)
    return table


@pytest.fixture
def receiver(dns):
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as mock:
        yield mock
