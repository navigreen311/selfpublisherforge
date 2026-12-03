"""Helper utilities for the auth module: token generation, email tokens, TOTP helpers."""

import hashlib
import hmac
import secrets
import struct
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import bcrypt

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
#   * stored as salted bcrypt (prefix "b1$"), the same scheme as passwords;
#   * checked with bcrypt.checkpw (constant-time), one use each.
# The cost factor is lower than for passwords: a 64-bit random code cannot be
# brute-forced at any cost, and a login may check up to 8 hashes.
# Codes stored in the old plain-SHA-256 form are no longer accepted; users who
# had them must disable and re-enable MFA to get new codes (TOTP still works).
_BACKUP_CODE_PREFIX = "b1$"
_BACKUP_CODE_BYTES = 8  # 64 bits
_BACKUP_CODE_BCRYPT_ROUNDS = 8


def _normalize_backup_code(code: str) -> bytes:
    return "".join(ch for ch in code if not ch.isspace() and ch != "-").upper().encode()


def generate_backup_codes(count: int = 8) -> list[str]:
    """Generate one-time-use backup codes: 64 random bits each, as XXXX-XXXX-XXXX-XXXX."""
    codes = []
    for _ in range(count):
        raw = secrets.token_hex(_BACKUP_CODE_BYTES).upper()
        codes.append("-".join(raw[i : i + 4] for i in range(0, len(raw), 4)))
    return codes


def hash_backup_code(code: str) -> str:
    """Salted bcrypt hash of a backup code, for storage."""
    hashed = bcrypt.hashpw(_normalize_backup_code(code), bcrypt.gensalt(rounds=_BACKUP_CODE_BCRYPT_ROUNDS))
    return _BACKUP_CODE_PREFIX + hashed.decode("ascii")


def consume_backup_code(stored: str | None, code: str) -> tuple[bool, str | None]:
    """Check *code* against the stored comma-separated hashes.

    Returns ``(matched, new_stored)``; on a match the used hash is removed so
    the code works once. Entries not in the ``b1$`` bcrypt form (legacy
    unsalted SHA-256) never match.
    """
    if not stored or not code:
        return False, stored
    candidate = _normalize_backup_code(code)
    entries = [e for e in stored.split(",") if e]
    for i, entry in enumerate(entries):
        if not entry.startswith(_BACKUP_CODE_PREFIX):
            continue
        try:
            hit = bcrypt.checkpw(candidate, entry[len(_BACKUP_CODE_PREFIX) :].encode("ascii"))
        except ValueError:
            hit = False
        if hit:
            del entries[i]
            return True, (",".join(entries) if entries else None)
    return False, stored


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
