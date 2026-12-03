"""Outbound HTTP to user-supplied URLs, without SSRF.

Stable interface for every package that fetches a URL a user gave it
(webhook targets, cover/knowledge imports, feed readers)::

    from app.core.safe_fetch import safe_get, safe_post, UnsafeURLError

    resp = await safe_post(url, json=payload, headers={"X-Signature": sig})

What it refuses (``UnsafeURLError``, before any connection is made):

* schemes other than ``http``/``https``, URLs with credentials, empty hosts;
* hosts that resolve to anything not globally routable: loopback, private
  (10/8, 172.16/12, 192.168/16, fc00::/7 incl. fd00::/8), link-local
  (169.254/16 incl. the cloud metadata address 169.254.169.254, fe80::/10),
  CGNAT 100.64/10, multicast, reserved, unspecified, IPv4-mapped IPv6 forms of
  all of those, and the AWS IPv6 metadata address fd00:ec2::254;
* ports other than 80/443 unless ``allowed_ports`` widens them.

Every address a name resolves to must pass, and the connection is then pinned
to the checked address (the request goes to that IP with the original
``Host`` header / TLS SNI), so a DNS answer that changes between check and
connect (rebinding) cannot redirect the request. Redirects are followed
manually, re-validating every hop. Responses are capped in size
(``max_bytes``) and time (``timeout``).

``SAFE_FETCH_ALLOW_PRIVATE=true`` (settings) disables the address check for
local development against services on localhost. It is false by default and
must stay false in production.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from app.config import get_settings

DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_REDIRECTS = 3
DEFAULT_ALLOWED_PORTS = frozenset({80, 443})

_REDIRECT_CODES = {301, 302, 303, 307, 308}

# Explicitly blocked even if a future Python marks them global.
_EXTRA_BLOCKED = [
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT
    ipaddress.ip_network("169.254.0.0/16"),  # link-local / cloud metadata
    ipaddress.ip_network("fd00::/8"),  # ULA (incl. AWS fd00:ec2::254)
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64 can reach IPv4 internals
    ipaddress.ip_network("2002::/16"),  # 6to4 embeds an IPv4 address
]


class UnsafeURLError(ValueError):
    """The URL (or a redirect hop) points somewhere we must not connect to."""


class ResponseTooLargeError(RuntimeError):
    """The response body exceeded ``max_bytes``."""


@dataclass(frozen=True, slots=True)
class SafeResponse:
    status_code: int
    headers: httpx.Headers
    content: bytes
    url: str

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        import json

        return json.loads(self.content)


def is_blocked_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True if ``ip`` is anything other than a public unicast address."""
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped or ip.sixtofour
        if mapped is not None and is_blocked_address(mapped):
            return True
        if ip.teredo is not None:
            return True
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return True
    return any(ip.version == net.version and ip in net for net in _EXTRA_BLOCKED)


async def _resolve(host: str, port: int) -> list[str]:
    """All addresses ``host`` resolves to (patched in tests)."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({info[4][0] for info in infos})


@dataclass(frozen=True, slots=True)
class _Target:
    url: str
    scheme: str
    host: str
    port: int
    ip: str


async def validate_url(url: str, *, allowed_ports: Iterable[int] = DEFAULT_ALLOWED_PORTS) -> _Target:
    """Check scheme, host, port and every resolved address. Returns the pin."""
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise UnsafeURLError(f"unparseable URL: {exc}") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise UnsafeURLError(f"scheme {scheme or '(none)'!r} is not allowed; use http or https")
    if parts.username or parts.password:
        raise UnsafeURLError("URLs with embedded credentials are not allowed")
    host = parts.hostname
    if not host:
        raise UnsafeURLError("URL has no host")
    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise UnsafeURLError("invalid port") from exc
    if port not in set(allowed_ports):
        raise UnsafeURLError(f"port {port} is not allowed")

    allow_private = bool(getattr(get_settings(), "SAFE_FETCH_ALLOW_PRIVATE", False))

    try:
        literal = ipaddress.ip_address(host)
        addresses = [str(literal)]
    except ValueError:
        try:
            addresses = await _resolve(host, port)
        except (OSError, UnicodeError) as exc:
            raise UnsafeURLError(f"could not resolve {host!r}") from exc
    if not addresses:
        raise UnsafeURLError(f"{host!r} resolved to no addresses")

    if not allow_private:
        for addr in addresses:
            if is_blocked_address(ipaddress.ip_address(addr.split("%", 1)[0])):
                raise UnsafeURLError(f"{host!r} resolves to a non-public address ({addr})")

    return _Target(url=url, scheme=scheme, host=host, port=port, ip=addresses[0])


def _pinned_url(target: _Target) -> str:
    """The request URL with the host replaced by the checked IP."""
    parts = urlsplit(target.url)
    ip = target.ip
    netloc_host = f"[{ip}]" if ":" in ip else ip
    default = 443 if target.scheme == "https" else 80
    netloc = netloc_host if target.port == default else f"{netloc_host}:{target.port}"
    return parts._replace(netloc=netloc).geturl()


def _host_header(target: _Target) -> str:
    default = 443 if target.scheme == "https" else 80
    return target.host if target.port == default else f"{target.host}:{target.port}"


async def _send_once(
    client: httpx.AsyncClient,
    method: str,
    target: _Target,
    *,
    headers: Mapping[str, str] | None,
    content: bytes | None,
    max_bytes: int,
) -> SafeResponse:
    req_headers = {k: v for k, v in (headers or {}).items() if k.lower() != "host"}
    req_headers["Host"] = _host_header(target)
    extensions = {"sni_hostname": target.host} if target.scheme == "https" else {}
    request = client.build_request(
        method,
        _pinned_url(target),
        headers=req_headers,
        content=content,
        extensions=extensions,
    )
    response = await client.send(request, stream=True)
    try:
        declared = response.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > max_bytes:
            raise ResponseTooLargeError(f"response declares {declared} bytes; limit is {max_bytes}")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > max_bytes:
                raise ResponseTooLargeError(f"response exceeded {max_bytes} bytes")
        return SafeResponse(response.status_code, response.headers, bytes(body), target.url)
    finally:
        await response.aclose()


async def safe_request(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    content: bytes | None = None,
    json: Any = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,  # noqa: ASYNC109  # per-hop cap applied to httpx and asyncio.wait_for
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    allowed_ports: Iterable[int] = DEFAULT_ALLOWED_PORTS,
    transport: httpx.AsyncBaseTransport | None = None,
) -> SafeResponse:
    """Validate, pin, send, follow redirects (re-validating each), cap size/time."""
    import json as _json

    method = method.upper()
    body = content
    send_headers = dict(headers or {})
    if json is not None:
        body = _json.dumps(json, default=str).encode("utf-8")
        send_headers.setdefault("Content-Type", "application/json")
    ports = frozenset(allowed_ports)

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout),
        follow_redirects=False,
        transport=transport,
        trust_env=False,
    ) as client:
        current = url
        for _hop in range(max_redirects + 1):
            target = await validate_url(current, allowed_ports=ports)
            try:
                resp = await asyncio.wait_for(
                    _send_once(client, method, target, headers=send_headers, content=body, max_bytes=max_bytes),
                    timeout=timeout,
                )
            except TimeoutError as exc:
                raise httpx.TimeoutException(f"request to {target.host} exceeded {timeout}s") from exc
            if resp.status_code not in _REDIRECT_CODES:
                return resp
            location = resp.headers.get("location")
            if not location:
                return resp
            nxt = urljoin(current, location)
            if urlsplit(nxt).hostname != urlsplit(current).hostname:
                # Credentials are for the host the caller named, not wherever it redirects.
                for name in [k for k in send_headers if k.lower() in ("authorization", "cookie")]:
                    send_headers.pop(name)
            current = nxt
            if resp.status_code == 303 or (resp.status_code in (301, 302) and method == "POST"):
                method, body = "GET", None
                send_headers.pop("Content-Type", None)
        raise UnsafeURLError(f"too many redirects (limit {max_redirects})")


async def safe_get(url: str, **kwargs: Any) -> SafeResponse:
    """GET a user-supplied URL safely. See module docstring."""
    return await safe_request("GET", url, **kwargs)


async def safe_post(url: str, **kwargs: Any) -> SafeResponse:
    """POST to a user-supplied URL safely (``json=`` or ``content=``)."""
    return await safe_request("POST", url, **kwargs)


__all__ = [
    "ResponseTooLargeError",
    "SafeResponse",
    "UnsafeURLError",
    "is_blocked_address",
    "safe_get",
    "safe_post",
    "safe_request",
    "validate_url",
]
