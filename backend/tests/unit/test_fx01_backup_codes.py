"""FX-01: MFA backup codes are long, keyed-hashed, single-use (CodeQL alert #4)."""

from __future__ import annotations

import hashlib
import string
from uuid import uuid4

import pytest

from app.config import get_settings
from app.core.security import hash_password
from app.models.organization import Organization
from app.models.user import User, UserRole
from app.modules.auth import service
from app.modules.auth.utils import (
    consume_backup_code,
    generate_backup_codes,
    generate_token_hash,
    generate_totp_secret,
    hash_backup_code,
)

PASSWORD = "StrongP@ss1"


def test_codes_carry_at_least_64_bits():
    codes = generate_backup_codes()
    assert len(codes) == 8
    assert len(set(codes)) == 8
    for code in codes:
        raw = code.replace("-", "")
        assert len(raw) >= 16
        assert set(raw) <= set(string.hexdigits.upper())


def test_stored_hash_is_keyed_not_plain_sha256():
    code = generate_backup_codes(1)[0]
    stored = hash_backup_code(code)
    assert stored.startswith("h1$")
    assert hashlib.sha256(code.encode()).hexdigest() not in stored
    assert generate_token_hash(code) not in stored


def test_hash_depends_on_the_app_secret(monkeypatch):
    code = "ABCD-EF01-2345-6789"
    before = hash_backup_code(code)
    monkeypatch.setattr(get_settings(), "SECRET_KEY", "a-different-secret-key-for-this-test")
    assert hash_backup_code(code) != before


def test_consume_is_single_use_and_tolerant_of_formatting():
    codes = generate_backup_codes(3)
    stored = ",".join(hash_backup_code(c) for c in codes)

    typed = codes[1].replace("-", "").lower()
    ok, stored = consume_backup_code(stored, typed)
    assert ok
    assert stored is not None and stored.count(",") == 1

    again, unchanged = consume_backup_code(stored, codes[1])
    assert not again
    assert unchanged == stored

    assert consume_backup_code(stored, "0000-0000-0000-0000") == (False, stored)
    assert consume_backup_code(None, codes[0]) == (False, None)


def test_legacy_sha256_codes_still_work_once():
    legacy = "A1B2C3D4"
    stored = f"{hashlib.sha256(legacy.encode()).hexdigest()},{hash_backup_code('1111-2222-3333-4444')}"
    ok, remaining = consume_backup_code(stored, legacy)
    assert ok
    assert remaining == hash_backup_code("1111-2222-3333-4444")
    assert consume_backup_code(remaining, legacy) == (False, remaining)

    ok, remaining = consume_backup_code(remaining, "1111-2222-3333-4444")
    assert ok and remaining is None


@pytest.mark.asyncio
async def test_setup_stores_keyed_hashes_and_a_code_logs_in_once(db_session):
    org = Organization(id=uuid4(), name="BC Org", slug=f"bc-{uuid4().hex[:8]}")
    db_session.add(org)
    user = User(
        id=uuid4(),
        org_id=org.id,
        email="backup@fx01mail.com",
        name="Backup",
        password_hash=hash_password(PASSWORD),
        role=UserRole.OWNER,
    )
    db_session.add(user)
    await db_session.flush()

    setup = await service.setup_mfa(db_session, user_id=user.id)
    stored = user.mfa_backup_codes.split(",")
    assert len(stored) == len(setup.backup_codes)
    assert all(s.startswith("h1$") for s in stored)
    assert not any(generate_token_hash(c) in stored for c in setup.backup_codes)

    user.mfa_enabled = True
    user.mfa_secret = user.mfa_secret or generate_totp_secret()
    await db_session.flush()

    code = setup.backup_codes[0]
    result = await service.authenticate(db_session, email=user.email, password=PASSWORD, mfa_code=code)
    assert "tokens" in result
    with pytest.raises(Exception, match="Invalid MFA code"):
        await service.authenticate(db_session, email=user.email, password=PASSWORD, mfa_code=code)
