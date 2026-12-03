"""Helper utilities for the auth module: token generation, email tokens, TOTP helpers."""

import hashlib
import hmac
import secrets
import struct
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from app.config import get_settings

settings = get_settings()


# ---------------------------------------------------------------------------
# Opaque token helpers (email verification, password reset)
# ---------------------------------------------------------------------------


def generate_token(nbytes: int = 32) -> str:
    """Generate a cryptographically-secure URL-safe token."""
    return secrets.token_urlsafe(nbytes)


def generate_token_hash(token: str) -> str:
    """Return a SHA-256 hex digest of *token* for safe DB storage."""
    return hashlib.sha256(token.encode()).hexdigest()


def token_expiry(hours: int = 24) -> datetime:
    """Return a UTC datetime *hours* from now."""
    return datetime.now(UTC) + timedelta(hours=hours)


# ---------------------------------------------------------------------------
# Backup codes
# ---------------------------------------------------------------------------


# Backup codes are short, human-typed secrets, so they are NOT stored with
# generate_token_hash (plain SHA-256, fine only for high-entropy tokens).
# They used to be: 8 hex chars = 32 bits, unsalted SHA-256, so a database
# dump gave every code back after ~4 billion hashes. Now:
#   * 64 bits per code (16 hex chars, shown as XXXX-XXXX-XXXX-XXXX);
#   * stored as HMAC-SHA256 keyed from the app SECRET_KEY (prefix "h1$"),
#     so the hashes are useless without the key, which is not in the DB;
#   * checked with hmac.compare_digest.
# Rotating SECRET_KEY invalidates stored backup codes (as it does every JWT).
_BACKUP_CODE_PREFIX = "h1$"
_BACKUP_CODE_BYTES = 8  # 64 bits


def _normalize_backup_code(code: str) -> str:
    return "".join(ch for ch in code if not ch.isspace() and ch != "-").upper()


def _backup_code_key() -> bytes:
    # Domain-separated from the JWT signing use of the same secret.
    return hashlib.sha256(b"spf-mfa-backup-code:" + get_settings().SECRET_KEY.encode()).digest()


def generate_backup_codes(count: int = 8) -> list[str]:
    """Generate one-time-use backup codes: 64 random bits each, as XXXX-XXXX-XXXX-XXXX."""
    codes = []
    for _ in range(count):
        raw = secrets.token_hex(_BACKUP_CODE_BYTES).upper()
        codes.append("-".join(raw[i : i + 4] for i in range(0, len(raw), 4)))
    return codes


def hash_backup_code(code: str) -> str:
    """Keyed hash of a backup code for storage (HMAC-SHA256, app-secret key)."""
    digest = hmac.new(_backup_code_key(), _normalize_backup_code(code).encode(), hashlib.sha256).hexdigest()
    return _BACKUP_CODE_PREFIX + digest


def consume_backup_code(stored: str | None, code: str) -> tuple[bool, str | None]:
    """Check *code* against the stored comma-separated hashes.

    Returns ``(matched, new_stored)``; on a match the used hash is removed so
    the code works once. Entries without the ``h1$`` prefix are legacy plain
    SHA-256 hashes of the old 8-char codes: still accepted so nobody is locked
    out, but they keep their old weakness until used — users should disable
    and re-enable MFA to get new codes.
    """
    if not stored or not code:
        return False, stored
    entries = [e for e in stored.split(",") if e]
    keyed = hash_backup_code(code)
    legacy_candidates = {
        hashlib.sha256(code.encode()).hexdigest(),
        hashlib.sha256(code.strip().upper().encode()).hexdigest(),
    }
    match_index = None
    for i, entry in enumerate(entries):
        if entry.startswith(_BACKUP_CODE_PREFIX):
            hit = hmac.compare_digest(entry, keyed)
        else:
            hit = any(hmac.compare_digest(entry, cand) for cand in legacy_candidates)
        if hit and match_index is None:
            match_index = i
    if match_index is None:
        return False, stored
    del entries[match_index]
    return True, (",".join(entries) if entries else None)


# ---------------------------------------------------------------------------
# TOTP (RFC 6238) — pure-Python implementation to avoid extra dependencies
# ---------------------------------------------------------------------------

_TOTP_DIGITS = 6
_TOTP_PERIOD = 30
_TOTP_SKEW = 1  # allow +/- 1 period


def generate_totp_secret(nbytes: int = 20) -> str:
    """Generate a random base32-encoded TOTP secret."""
    import base64

    raw = secrets.token_bytes(nbytes)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def _hotp(secret_b32: str, counter: int) -> str:
    """Compute a 6-digit HOTP value (RFC 4226)."""
    import base64

    # Pad the base32 secret
    padded = secret_b32 + "=" * (-len(secret_b32) % 8)
    key = base64.b32decode(padded.upper())
    msg = struct.pack(">Q", counter)
    h = hmac.new(key, msg, hashlib.sha1).digest()
    offset = h[-1] & 0x0F
    truncated = struct.unpack(">I", h[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(truncated % (10**_TOTP_DIGITS)).zfill(_TOTP_DIGITS)


def verify_totp(secret_b32: str, code: str) -> bool:
    """Verify a TOTP code with +/- 1 period skew tolerance."""
    now = int(time.time())
    for offset in range(-_TOTP_SKEW, _TOTP_SKEW + 1):
        counter = (now // _TOTP_PERIOD) + offset
        if hmac.compare_digest(_hotp(secret_b32, counter), code):
            return True
    return False


def build_totp_uri(secret: str, email: str, issuer: str | None = None) -> str:
    """Build an otpauth:// URI for QR-code provisioning."""
    issuer = issuer or settings.APP_NAME
    label = quote(f"{issuer}:{email}", safe="")
    params = f"secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits={_TOTP_DIGITS}&period={_TOTP_PERIOD}"
    return f"otpauth://totp/{label}?{params}"
