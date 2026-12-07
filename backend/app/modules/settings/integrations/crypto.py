"""Encryption at rest for integration credentials.

Fernet (AES-128-CBC + HMAC-SHA256) with a key derived from ``SECRET_KEY`` under
its own context string, so a token minted here cannot be decrypted by another
module's helper and vice versa. Changing ``SECRET_KEY`` makes every stored
credential undecryptable: the organization must reconnect.

Module-local on purpose. P-06 has an equivalent helper inside ``webhooks/**``;
importing across packages is not allowed in the sprint, and there is no shared
one in ``core``. A single ``core`` helper is escalated in
PARALLEL_BUILD_ESCALATION.md.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings

_CONTEXT = b"spf-integration-credentials-v1:"


class CredentialDecryptionError(RuntimeError):
    """Stored credentials cannot be decrypted (``SECRET_KEY`` changed?)."""


def _fernet() -> Fernet:
    material = hashlib.sha256(_CONTEXT + get_settings().SECRET_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(material))


def encrypt_credentials(credentials: dict[str, str]) -> str:
    """Serialize and encrypt a credentials mapping into an opaque token."""
    payload = json.dumps(credentials, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return _fernet().encrypt(payload).decode("ascii")


def decrypt_credentials(token: str) -> dict[str, Any]:
    """Inverse of :func:`encrypt_credentials`."""
    try:
        raw = _fernet().decrypt(token.encode("ascii"))
    except InvalidToken as exc:
        raise CredentialDecryptionError(
            "integration credentials cannot be decrypted; reconnect the integration"
        ) from exc
    value = json.loads(raw.decode("utf-8"))
    if not isinstance(value, dict):
        raise CredentialDecryptionError("integration credentials are malformed; reconnect the integration")
    return value
