"""Webhook signing secrets: generation, encryption at rest, HMAC signatures.

The scheme (documented for receivers in ``docs/webhooks.md``)::

    X-SPF-Timestamp: <unix seconds>
    X-SPF-Signature: t=<unix seconds>,v1=<hex hmac>[,v1=<hex hmac>]

    v1 = hex(HMAC-SHA256(key=<endpoint secret, utf-8>,
                         msg=f"{timestamp}.".encode() + <raw request body>))

During a secret rotation's overlap window the header carries one ``v1`` per
valid secret (newest first); a receiver accepts the request if ANY ``v1``
matches the secret it holds, and rejects timestamps older than its tolerance
(we recommend 5 minutes) to stop replays.

Secrets are stored Fernet-encrypted with a key derived from ``SECRET_KEY``,
so a database dump alone does not let anyone forge deliveries. Changing
``SECRET_KEY`` makes stored secrets undecryptable: rotate every endpoint's
secret after changing it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from collections.abc import Iterable

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings

SECRET_PREFIX = "whsec_"  # noqa: S105  # a public prefix, not a secret
SIGNATURE_VERSION = "v1"
DEFAULT_TOLERANCE_SECONDS = 300


class SecretDecryptionError(RuntimeError):
    """A stored secret cannot be decrypted (SECRET_KEY changed?)."""


def generate_secret() -> str:
    """A new signing secret: ``whsec_`` + 32 random bytes, url-safe base64."""
    return SECRET_PREFIX + secrets.token_urlsafe(32)


def _fernet() -> Fernet:
    material = hashlib.sha256(b"spf-webhook-secret-v1:" + get_settings().SECRET_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(material))


def encrypt_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise SecretDecryptionError("webhook secret cannot be decrypted; rotate the endpoint secret") from exc


def compute_signature(secret: str, timestamp: int, body: bytes) -> str:
    """Hex HMAC-SHA256 of ``f"{timestamp}.".encode() + body`` keyed by ``secret``."""
    message = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def signature_header(secrets_: Iterable[str], timestamp: int, body: bytes) -> str:
    """``t=<ts>,v1=<sig>[,v1=<sig>]`` -- one ``v1`` per currently valid secret."""
    parts = [f"t={timestamp}"]
    parts.extend(f"{SIGNATURE_VERSION}={compute_signature(s, timestamp, body)}" for s in secrets_)
    return ",".join(parts)


def verify_signature(
    secret: str,
    header: str,
    body: bytes,
    *,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
    now: float | None = None,
) -> bool:
    """Reference receiver-side verification (the algorithm in docs/webhooks.md)."""
    timestamp: int | None = None
    candidates: list[str] = []
    for item in header.split(","):
        key, _, value = item.strip().partition("=")
        if key == "t" and value.isdigit():
            timestamp = int(value)
        elif key == SIGNATURE_VERSION and value:
            candidates.append(value)
    if timestamp is None or not candidates:
        return False
    current = time.time() if now is None else now
    if abs(current - timestamp) > tolerance_seconds:
        return False
    expected = compute_signature(secret, timestamp, body)
    return any(hmac.compare_digest(expected, c) for c in candidates)


__all__ = [
    "DEFAULT_TOLERANCE_SECONDS",
    "SECRET_PREFIX",
    "SecretDecryptionError",
    "compute_signature",
    "decrypt_secret",
    "encrypt_secret",
    "generate_secret",
    "signature_header",
    "verify_signature",
]
