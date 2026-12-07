"""Unit tests for the users service layer.

Tests cover user profile management, organization operations, member management,
invitation flow, role changes, session management, and API key operations.
"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.core.exceptions import AppException
from app.core.security import hash_password
from app.models.user import User
from app.modules.users.api_keys import generate_api_key
from app.modules.users.service import UserService, _role_level

# Q-01: these tables are tenant tables now; the module calls services and
# reads rows directly with explicit org ids, outside any request.
pytestmark = pytest.mark.usefixtures("tenant_bypass")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _seed_user_and_org(db, email="user@test.com", role="owner", org_name="TestOrg"):
    """Create an organization and a user, return both."""
    from app.models.organization import Organization

    org_id = uuid4()
    org = Organization(
        id=org_id,
        name=org_name,
        slug=f"{org_name.lower()}-{str(org_id)[:8]}",
    )
    db.add(org)

    user_id = uuid4()
    user = User(
        id=user_id,
        org_id=org_id,
        email=email,
        name="Test User",
        password_hash=hash_password("StrongP@ss1"),
        role=role,
        email_verified=True,
    )
    db.add(user)
    await db.flush()
    return org, user


async def _seed_session(db, user_id):
    """Create a user session."""
    from sqlalchemy import text as sa_text

    session_id = uuid4()
    await db.execute(
        sa_text(
            "INSERT INTO user_sessions (id, user_id, token_hash, ip_address, user_agent, created_at, last_active_at) "
            "VALUES (:sid, :uid, :th, :ip, :ua, :created, :active)"
        ),
        {
            "sid": session_id,
            "uid": user_id,
            "th": "dummyhash",
            "ip": "127.0.0.1",
            "ua": "TestAgent/1.0",
            "created": datetime.now(UTC),
            "active": datetime.now(UTC),
        },
    )
    await db.flush()
    return session_id


# ---------------------------------------------------------------------------
# User Profile tests
# ---------------------------------------------------------------------------


class TestUserProfile:
    @pytest.mark.asyncio
    async def test_get_user_profile_success(self, db_session):
        _, user = await _seed_user_and_org(db_session)
        profile = await UserService.get_user_profile(db_session, user.id)
        assert profile["email"] == user.email
        assert profile["name"] == user.name
        assert profile["role"] == user.role

    @pytest.mark.asyncio
    async def test_get_user_profile_not_found(self, db_session):
        with pytest.raises(AppException) as exc_info:
            await UserService.get_user_profile(db_session, uuid4())
        assert exc_info.value.code == "USER_NOT_FOUND"

    @pytest.mark.asyncio
    async def test_update_user_profile_success(self, db_session):
        _, user = await _seed_user_and_org(db_session, email="old@test.com")
        updated = await UserService.update_user_profile(
            db_session,
            user.id,
            {"name": "New Name", "email": "new@test.com"},
        )
        assert updated["name"] == "New Name"
        assert updated["email"] == "new@test.com"

    @pytest.mark.asyncio
    async def test_update_user_profile_no_fields(self, db_session):
        _, user = await _seed_user_and_org(db_session)
        with pytest.raises(AppException) as exc_info:
            await UserService.update_user_profile(db_session, user.id, {})
        assert exc_info.value.code == "NO_FIELDS"

    @pytest.mark.asyncio
    async def test_update_preferences_success(self, db_session):
        _, user = await _seed_user_and_org(db_session)
        updated = await UserService.update_preferences(
            db_session,
            user.id,
            {"theme": "dark", "notifications": True},
        )
        # Preferences should be merged
        from sqlalchemy import select

        result = await db_session.execute(select(User).where(User.id == user.id))
        u = result.scalar_one()
        assert u.preferences["theme"] == "dark"
        assert u.preferences["notifications"] is True


# ---------------------------------------------------------------------------
# Session Management tests
# ---------------------------------------------------------------------------


class TestSessionManagement:
    @pytest.mark.asyncio
    async def test_list_sessions_empty(self, db_session):
        _, user = await _seed_user_and_org(db_session)
        sessions = await UserService.list_sessions(db_session, user.id)
        assert sessions == []

    @pytest.mark.asyncio
    async def test_list_sessions_with_data(self, db_session):
        _, user = await _seed_user_and_org(db_session)
        await _seed_session(db_session, user.id)
        sessions = await UserService.list_sessions(db_session, user.id)
        assert len(sessions) == 1
        assert sessions[0]["user_agent"] == "TestAgent/1.0"

    @pytest.mark.asyncio
    async def test_revoke_session_success(self, db_session):
        _, user = await _seed_user_and_org(db_session)
        session_id = await _seed_session(db_session, user.id)
        await UserService.revoke_session(db_session, user.id, session_id)
        # Session should no longer appear in active sessions
        sessions = await UserService.list_sessions(db_session, user.id)
        assert len(sessions) == 0

    @pytest.mark.asyncio
    async def test_revoke_session_not_found(self, db_session):
        _, user = await _seed_user_and_org(db_session)
        with pytest.raises(AppException) as exc_info:
            await UserService.revoke_session(db_session, user.id, uuid4())
        assert exc_info.value.code == "SESSION_NOT_FOUND"


# ---------------------------------------------------------------------------
# Organization tests
# ---------------------------------------------------------------------------


class TestOrganization:
    @pytest.mark.asyncio
    async def test_get_org_success(self, db_session):
        org, _ = await _seed_user_and_org(db_session, org_name="MyOrg")
        result = await UserService.get_org(db_session, org.id)
        assert result["name"] == "MyOrg"

    @pytest.mark.asyncio
    async def test_get_org_not_found(self, db_session):
        with pytest.raises(AppException) as exc_info:
            await UserService.get_org(db_session, uuid4())
        assert exc_info.value.code == "ORG_NOT_FOUND"

    @pytest.mark.asyncio
    async def test_update_org_owner_success(self, db_session):
        org, user = await _seed_user_and_org(db_session, role="owner")
        current_user = {"user_id": user.id, "role": "owner"}
        updated = await UserService.update_org(
            db_session,
            org.id,
            {"name": "Updated Org"},
            current_user,
        )
        assert updated["name"] == "Updated Org"

    @pytest.mark.asyncio
    async def test_update_org_admin_success(self, db_session):
        org, user = await _seed_user_and_org(db_session, role="admin")
        current_user = {"user_id": user.id, "role": "admin"}
        updated = await UserService.update_org(
            db_session,
            org.id,
            {"name": "Admin Updated"},
            current_user,
        )
        assert updated["name"] == "Admin Updated"

    @pytest.mark.asyncio
    async def test_update_org_forbidden(self, db_session):
        org, user = await _seed_user_and_org(db_session, role="editor")
        current_user = {"user_id": user.id, "role": "editor"}
        with pytest.raises(AppException) as exc_info:
            await UserService.update_org(
                db_session,
                org.id,
                {"name": "Should Fail"},
                current_user,
            )
        assert exc_info.value.code == "FORBIDDEN"

    @pytest.mark.asyncio
    async def test_update_org_no_fields(self, db_session):
        org, user = await _seed_user_and_org(db_session, role="owner")
        current_user = {"user_id": user.id, "role": "owner"}
        with pytest.raises(AppException) as exc_info:
            await UserService.update_org(db_session, org.id, {}, current_user)
        assert exc_info.value.code == "NO_FIELDS"


# Member management (invite / role change / removal) moved to /api/v1/team/*
# (P-04); UserService no longer has it, so its tests went with it (P-01, E-1).


# ---------------------------------------------------------------------------
# API Key tests
# ---------------------------------------------------------------------------


class TestAPIKeys:
    @pytest.mark.asyncio
    async def test_create_api_key_success(self, db_session):
        org, user = await _seed_user_and_org(db_session, role="owner")
        current_user = {"user_id": user.id, "role": "owner"}
        key_data = await UserService.create_api_key(
            db_session,
            org.id,
            {"name": "Test Key", "scopes": ["read", "write"]},
            current_user,
        )
        assert key_data["name"] == "Test Key"
        assert key_data["scopes"] == ["read", "write"]
        assert key_data["key"] is not None  # Raw key returned once
        assert key_data["prefix"] is not None

    @pytest.mark.asyncio
    async def test_create_api_key_with_expiry(self, db_session):
        org, user = await _seed_user_and_org(db_session, role="admin")
        current_user = {"user_id": user.id, "role": "admin"}
        key_data = await UserService.create_api_key(
            db_session,
            org.id,
            {"name": "Expiring Key", "expires_in_days": 30},
            current_user,
        )
        assert key_data["expires_at"] is not None
        assert key_data["expires_at"] > datetime.now(UTC)

    @pytest.mark.asyncio
    async def test_create_api_key_forbidden(self, db_session):
        org, user = await _seed_user_and_org(db_session, role="viewer")
        current_user = {"user_id": user.id, "role": "viewer"}
        with pytest.raises(AppException) as exc_info:
            await UserService.create_api_key(
                db_session,
                org.id,
                {"name": "Forbidden Key"},
                current_user,
            )
        assert exc_info.value.code == "FORBIDDEN"

    @pytest.mark.asyncio
    async def test_list_api_keys_empty(self, db_session):
        org, _ = await _seed_user_and_org(db_session)
        keys = await UserService.list_api_keys(db_session, org.id)
        assert keys == []

    @pytest.mark.asyncio
    async def test_list_api_keys_with_data(self, db_session):
        org, user = await _seed_user_and_org(db_session, role="owner")
        current_user = {"user_id": user.id, "role": "owner"}
        await UserService.create_api_key(
            db_session,
            org.id,
            {"name": "Key 1"},
            current_user,
        )
        keys = await UserService.list_api_keys(db_session, org.id)
        assert len(keys) == 1
        assert keys[0]["name"] == "Key 1"
        assert "key" not in keys[0]  # Raw key not returned in list

    @pytest.mark.asyncio
    async def test_revoke_api_key_success(self, db_session):
        org, user = await _seed_user_and_org(db_session, role="owner")
        current_user = {"user_id": user.id, "role": "owner"}
        key_data = await UserService.create_api_key(
            db_session,
            org.id,
            {"name": "To Revoke"},
            current_user,
        )
        await UserService.revoke_api_key(db_session, org.id, key_data["id"], current_user)
        # Key should no longer be in active list
        keys = await UserService.list_api_keys(db_session, org.id)
        assert len(keys) == 0

    @pytest.mark.asyncio
    async def test_revoke_api_key_forbidden(self, db_session):
        org, user = await _seed_user_and_org(db_session, role="viewer")
        current_user = {"user_id": user.id, "role": "viewer"}
        with pytest.raises(AppException) as exc_info:
            await UserService.revoke_api_key(db_session, org.id, uuid4(), current_user)
        assert exc_info.value.code == "FORBIDDEN"

    @pytest.mark.asyncio
    async def test_revoke_api_key_not_found(self, db_session):
        org, user = await _seed_user_and_org(db_session, role="owner")
        current_user = {"user_id": user.id, "role": "owner"}
        with pytest.raises(AppException) as exc_info:
            await UserService.revoke_api_key(db_session, org.id, uuid4(), current_user)
        assert exc_info.value.code == "API_KEY_NOT_FOUND"


# ---------------------------------------------------------------------------
# Helper function tests
# ---------------------------------------------------------------------------


class TestHelperFunctions:
    def test_role_level(self):
        assert _role_level("owner") == 100
        assert _role_level("admin") == 80
        assert _role_level("editor") == 60
        assert _role_level("writer") == 40
        assert _role_level("viewer") == 20
        assert _role_level("unknown") == 0

    def test_generate_api_key(self):
        key, prefix, _hash = generate_api_key()  # P-01: one implementation, spf_ keys
        assert len(key) > 20
        assert len(prefix) == 12 and prefix.startswith("spf_")
        assert key.startswith(prefix)
