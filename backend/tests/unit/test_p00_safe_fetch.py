"""SSRF-safe outbound HTTP (P-00): app/core/safe_fetch.py.

Fails on main: the module does not exist there.
DNS is faked by patching ``_resolve``; HTTP by an httpx.MockTransport, so no
test touches the network.
"""

from __future__ import annotations

import ipaddress

import httpx
import pytest

from app.core import safe_fetch
from app.core.safe_fetch import (
    ResponseTooLargeError,
    UnsafeURLError,
    is_blocked_address,
    safe_get,
    safe_post,
    validate_url,
)

PUBLIC_IP = "93.184.216.34"


@pytest.fixture
def dns(monkeypatch):
    """Map hostnames to addresses for the duration of a test."""
    table: dict[str, list[str]] = {}

    async def fake_resolve(host: str, port: int) -> list[str]:
        if host not in table:
            raise OSError(f"no such host {host}")
        return table[host]

    monkeypatch.setattr(safe_fetch, "_resolve", fake_resolve)
    return table


def _transport(handler):
    return httpx.MockTransport(handler)


# ---------------------------------------------------------------------------
# Address classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "addr",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",  # cloud metadata
        "169.254.1.1",
        "100.64.0.1",  # CGNAT
        "0.0.0.0",  # noqa: S104  # an address under test, not a bind
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fd00::1",
        "fd00:ec2::254",  # AWS IPv6 metadata
        "fc00::1",
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "::ffff:169.254.169.254",
        "64:ff9b::a9fe:a9fe",  # NAT64 of 169.254.169.254
        "2002:a9fe:a9fe::1",  # 6to4 of 169.254.169.254
    ],
)
def test_non_public_addresses_are_blocked(addr):
    assert is_blocked_address(ipaddress.ip_address(addr))


@pytest.mark.parametrize("addr", [PUBLIC_IP, "1.1.1.1", "2606:4700:4700::1111"])
def test_public_addresses_are_allowed(addr):
    assert not is_blocked_address(ipaddress.ip_address(addr))


# ---------------------------------------------------------------------------
# URL validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "gopher://example.com/",
        "ftp://example.com/x",
        "javascript:alert(1)",
        "http://user:pw@example.com/",
        "http:///nohost",
        "http://example.com:8080/",  # port not allowed by default
    ],
)
async def test_bad_urls_are_refused(dns, url):
    dns["example.com"] = [PUBLIC_IP]
    with pytest.raises(UnsafeURLError):
        await validate_url(url)


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "http://10.0.0.5/"]
)
async def test_literal_private_ips_are_refused(dns, url):
    with pytest.raises(UnsafeURLError, match="non-public"):
        await validate_url(url)


async def test_a_name_resolving_to_a_private_address_is_refused(dns):
    dns["internal.example.com"] = ["10.0.0.7"]
    with pytest.raises(UnsafeURLError, match="non-public"):
        await validate_url("https://internal.example.com/hook")


async def test_any_private_answer_among_several_is_refused(dns):
    dns["mixed.example.com"] = [PUBLIC_IP, "127.0.0.1"]
    with pytest.raises(UnsafeURLError):
        await validate_url("https://mixed.example.com/")


async def test_unresolvable_host_is_refused(dns):
    with pytest.raises(UnsafeURLError, match="resolve"):
        await validate_url("https://nowhere.invalid/")


async def test_allowed_ports_can_be_widened(dns):
    dns["example.com"] = [PUBLIC_IP]
    target = await validate_url("http://example.com:8443/", allowed_ports={8443})
    assert target.port == 8443


async def test_allow_private_setting_disables_the_address_check(dns, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "SAFE_FETCH_ALLOW_PRIVATE", True)
    target = await validate_url("http://127.0.0.1/")
    assert target.ip == "127.0.0.1"


# ---------------------------------------------------------------------------
# Requests: pinning, redirects, caps
# ---------------------------------------------------------------------------


async def test_get_connects_to_the_checked_ip_with_the_original_host(dns):
    dns["hooks.example.com"] = [PUBLIC_IP]
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["host"] = request.headers["host"]
        return httpx.Response(200, json={"ok": True})

    resp = await safe_get("https://hooks.example.com/x?y=1", transport=_transport(handler))
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    assert seen["url"] == f"https://{PUBLIC_IP}/x?y=1"
    assert seen["host"] == "hooks.example.com"


async def test_post_sends_json(dns):
    dns["hooks.example.com"] = [PUBLIC_IP]
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content
        seen["ctype"] = request.headers["content-type"]
        return httpx.Response(204)

    resp = await safe_post("https://hooks.example.com/in", json={"a": 1}, transport=_transport(handler))
    assert resp.status_code == 204
    assert seen["body"] == b'{"a": 1}'
    assert seen["ctype"] == "application/json"


async def test_redirect_to_a_private_address_is_refused(dns):
    dns["evil.example.com"] = [PUBLIC_IP]
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})

    with pytest.raises(UnsafeURLError, match="non-public"):
        await safe_get("https://evil.example.com/start", transport=_transport(handler))
    assert len(calls) == 1  # the metadata address was never contacted


async def test_redirect_to_a_name_that_resolves_private_is_refused(dns):
    dns["evil.example.com"] = [PUBLIC_IP]
    dns["rebind.example.com"] = ["127.0.0.1"]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(307, headers={"location": "https://rebind.example.com/admin"})

    with pytest.raises(UnsafeURLError):
        await safe_post("https://evil.example.com/start", json={}, transport=_transport(handler))


async def test_public_redirects_are_followed_and_capped(dns):
    dns["a.example.com"] = [PUBLIC_IP]
    dns["b.example.com"] = ["1.1.1.1"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "a.example.com":
            return httpx.Response(301, headers={"location": "https://b.example.com/final"})
        return httpx.Response(200, text="done")

    resp = await safe_get("https://a.example.com/", transport=_transport(handler))
    assert resp.text == "done"
    assert resp.url == "https://b.example.com/final"

    def loop(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://a.example.com/again"})

    with pytest.raises(UnsafeURLError, match="too many redirects"):
        await safe_get("https://a.example.com/", transport=_transport(loop), max_redirects=2)


async def test_credentials_are_not_forwarded_to_another_host(dns):
    dns["a.example.com"] = [PUBLIC_IP]
    dns["b.example.com"] = ["1.1.1.1"]
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "a.example.com":
            return httpx.Response(302, headers={"location": "https://b.example.com/"})
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200)

    await safe_get("https://a.example.com/", headers={"Authorization": "Bearer s3cret"}, transport=_transport(handler))
    assert seen["auth"] is None


async def test_oversized_responses_are_refused(dns):
    dns["big.example.com"] = [PUBLIC_IP]

    def declared(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": "999999"}, content=b"x")

    with pytest.raises(ResponseTooLargeError):
        await safe_get("https://big.example.com/", transport=_transport(declared), max_bytes=100)

    def streamed(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 500)

    with pytest.raises(ResponseTooLargeError):
        await safe_get("https://big.example.com/", transport=_transport(streamed), max_bytes=100)


async def test_slow_responses_time_out(dns):
    import asyncio

    dns["slow.example.com"] = [PUBLIC_IP]

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(2)
        return httpx.Response(200)

    with pytest.raises(httpx.TimeoutException):
        await safe_get("https://slow.example.com/", transport=_transport(slow), timeout=0.2)
