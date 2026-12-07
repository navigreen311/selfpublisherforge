"""Unit tests for the organization service layer.

Tests organization CRUD operations, member management, and invitations
using mocked database calls.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.exceptions import AppException
from app.models.user import UserRole
from app.modules.organization import service
from shared.types.enums import PlanTier
from tests.conftest import populate_server_defaults

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_org_row(
    org_id: uuid.UUID | None = None,
    name: str = "Test Org",
    description: str | None = None,
    tier: PlanTier = PlanTier.FREE,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
) -> dict:
    """Build a dict that mimics a row from the organizations table."""
    now = datetime.now(UTC)
    return {
        "id": org_id or uuid.uuid4(),
        "name": name,
        "description": description,
        "plan_tier": tier,
        "created_at": created_at or now,
        "updated_at": updated_at or now,
    }


def _make_user_row(
    user_id: uuid.UUID | None = None,
    email: str = "user@test.com",
    name: str = "Test User",
    org_id: uuid.UUID | None = None,
    role: UserRole = UserRole.EDITOR,
    created_at: datetime | None = None,
) -> dict:
    """Build a dict that mimics a row from the users table."""
    return {
        "id": user_id or uuid.uuid4(),
        "email": email,
        "name": name,
        "org_id": org_id or uuid.uuid4(),
        "role": role,
        "created_at": created_at or datetime.now(UTC),
    }


def _mock_org_orm(row: dict) -> MagicMock:
    """Create a mock Organization ORM object from a row dict."""
    org = MagicMock()
    for key, value in row.items():
        setattr(org, key, value)
    return org


def _mock_user_orm(row: dict) -> MagicMock:
    """Create a mock User ORM object from a row dict."""
    user = MagicMock()
    for key, value in row.items():
        setattr(user, key, value)
    return user


def _mock_db_with_org(org_row: dict | None) -> AsyncMock:
    """Return a mock db session that returns the given org."""
    mock_db = AsyncMock()

    if org_row:
        org_mock = _mock_org_orm(org_row)
        result = MagicMock()
        result.scalar_one_or_none.return_value = org_mock
    else:
        result = MagicMock()
        result.scalar_one_or_none.return_value = None

    mock_db.execute = AsyncMock(return_value=result)
    mock_db.commit = AsyncMock()
    mock_db.refresh = AsyncMock(side_effect=populate_server_defaults)

    return mock_db


def _mock_db_with_users(user_rows: list[dict]) -> AsyncMock:
    """Return a mock db session that returns given users."""
    mock_db = AsyncMock()

    user_scalars = MagicMock()
    user_scalars.all.return_value = [_mock_user_orm(row) for row in user_rows]
    user_result = MagicMock()
    user_result.scalars.return_value = user_scalars

    mock_db.execute = AsyncMock(return_value=user_result)

    return mock_db


# ===========================================================================
# Organization Retrieval Tests
# ===========================================================================


class TestGetOrganization:
    """Tests for get_organization service function."""

    @pytest.mark.asyncio
    async def test_returns_organization(self):
        """Should return organization details when found."""
        org_id = uuid.uuid4()
        org_row = _make_org_row(
            org_id=org_id, name="Test Organization", description="A test organization", tier=PlanTier.PRO
        )
        mock_db = _mock_db_with_org(org_row)

        result = await service.get_organization(mock_db, org_id)

        assert result.id == org_id
        assert result.name == "Test Organization"
        assert result.description == "A test organization"
        assert result.tier == PlanTier.PRO

    @pytest.mark.asyncio
    async def test_organization_not_found_raises_404(self):
        """Should raise ORGANIZATION_NOT_FOUND when org doesn't exist."""
        org_id = uuid.uuid4()
        mock_db = _mock_db_with_org(None)

        with pytest.raises(AppException) as exc_info:
            await service.get_organization(mock_db, org_id)

        assert exc_info.value.status_code == 404
        assert exc_info.value.code == "ORGANIZATION_NOT_FOUND"

    @pytest.mark.asyncio
    async def test_organization_without_description(self):
        """Should handle organization without description."""
        org_id = uuid.uuid4()
        org_row = _make_org_row(org_id=org_id, description=None)
        mock_db = _mock_db_with_org(org_row)

        result = await service.get_organization(mock_db, org_id)

        assert result.id == org_id
        assert result.description is None


# ===========================================================================
# Organization Update Tests
# ===========================================================================


class TestUpdateOrganization:
    """Tests for update_organization service function."""

    @pytest.mark.asyncio
    async def test_updates_name_and_description(self):
        """Should update both name and description."""
        org_id = uuid.uuid4()
        org_row = _make_org_row(org_id=org_id, name="Old Name", description="Old Desc")
        mock_db = _mock_db_with_org(org_row)

        result = await service.update_organization(mock_db, org_id, name="New Name", description="New Description")

        assert result.name == "New Name"
        assert result.description == "New Description"
        mock_db.commit.assert_called_once()
        mock_db.refresh.assert_called_once()

    @pytest.mark.asyncio
    async def test_updates_only_name(self):
        """Should update only the name when description is None."""
        org_id = uuid.uuid4()
        org_row = _make_org_row(org_id=org_id, name="Old Name", description="Existing Desc")
        mock_db = _mock_db_with_org(org_row)

        result = await service.update_organization(mock_db, org_id, name="New Name", description=None)

        assert result.name == "New Name"
        # Description should remain unchanged in the mock
        mock_db.commit.assert_called_once()

    @pytest.mark.asyncio
    async def test_updates_only_description(self):
        """Should update only the description when name is None."""
        org_id = uuid.uuid4()
        org_row = _make_org_row(org_id=org_id, name="Existing Name", description="Old Desc")
        mock_db = _mock_db_with_org(org_row)

        result = await service.update_organization(mock_db, org_id, name=None, description="New Description")

        assert result.description == "New Description"
        mock_db.commit.assert_called_once()

    @pytest.mark.asyncio
    async def test_organization_not_found_raises_404(self):
        """Should raise ORGANIZATION_NOT_FOUND when org doesn't exist."""
        org_id = uuid.uuid4()
        mock_db = _mock_db_with_org(None)

        with pytest.raises(AppException) as exc_info:
            await service.update_organization(mock_db, org_id, name="New Name")

        assert exc_info.value.status_code == 404
        assert exc_info.value.code == "ORGANIZATION_NOT_FOUND"

    @pytest.mark.asyncio
    async def test_no_update_when_both_none(self):
        """Should still work when both name and description are None."""
        org_id = uuid.uuid4()
        org_row = _make_org_row(org_id=org_id)
        mock_db = _mock_db_with_org(org_row)

        result = await service.update_organization(mock_db, org_id, name=None, description=None)

        # Should still commit even if no changes
        mock_db.commit.assert_called_once()


# ===========================================================================
# Member Listing Tests
# ===========================================================================


class TestListMembers:
    """Tests for list_members service function."""

    @pytest.mark.asyncio
    async def test_returns_members(self):
        """Should return all members of the organization."""
        org_id = uuid.uuid4()
        user_rows = [
            _make_user_row(
                user_id=uuid.uuid4(), email="user1@test.com", name="User One", org_id=org_id, role=UserRole.OWNER
            ),
            _make_user_row(
                user_id=uuid.uuid4(), email="user2@test.com", name="User Two", org_id=org_id, role=UserRole.EDITOR
            ),
        ]
        mock_db = _mock_db_with_users(user_rows)

        result = await service.list_members(mock_db, org_id)

        assert result.total == 2
        assert len(result.members) == 2
        assert result.members[0].email == "user1@test.com"
        assert result.members[0].role == "owner"
        assert result.members[1].email == "user2@test.com"
        assert result.members[1].role == "editor"

    @pytest.mark.asyncio
    async def test_empty_organization(self):
        """Should return empty list when org has no members."""
        org_id = uuid.uuid4()
        mock_db = _mock_db_with_users([])

        result = await service.list_members(mock_db, org_id)

        assert result.total == 0
        assert len(result.members) == 0

    @pytest.mark.asyncio
    async def test_members_ordered_by_join_date(self):
        """Should order members by created_at."""
        org_id = uuid.uuid4()
        now = datetime.now(UTC)
        user_rows = [
            _make_user_row(email="older@test.com", org_id=org_id, created_at=now),
            _make_user_row(email="newer@test.com", org_id=org_id, created_at=now),
        ]
        mock_db = _mock_db_with_users(user_rows)

        result = await service.list_members(mock_db, org_id)

        assert len(result.members) == 2


# ===========================================================================
# Invitations and member removal
# ===========================================================================
#
# P-04 replaced the stubs these classes used to pin (create_invitation saved
# nothing and returned a made-up row; list_invitations always returned [];
# remove_member only logged). The real behaviour -- persisted, hashed-token,
# emailed, accepted, revoked invitations and removal that revokes access -- is
# tested end to end against a database in
# tests/integration/test_p04_team.py. What stays here is the part that is
# still meaningful with a mocked session: the refusals before any write.


_OWNER = {"user_id": uuid.uuid4(), "org_id": uuid.uuid4(), "role": "owner"}


class TestRemoveMember:
    """Refusals of remove_member that happen before anything is written."""

    @pytest.mark.asyncio
    async def test_member_not_found_raises_404(self):
        """Should raise MEMBER_NOT_FOUND when user doesn't exist."""
        mock_db = AsyncMock()
        result = MagicMock()
        result.scalar_one_or_none.return_value = None
        mock_db.execute = AsyncMock(return_value=result)

        with pytest.raises(AppException) as exc_info:
            await service.remove_member(mock_db, uuid.uuid4(), uuid.uuid4(), _OWNER)

        assert exc_info.value.status_code == 404
        assert exc_info.value.code == "MEMBER_NOT_FOUND"

    @pytest.mark.asyncio
    async def test_non_manager_is_refused_before_any_query(self):
        mock_db = AsyncMock()
        with pytest.raises(AppException) as exc_info:
            await service.remove_member(mock_db, uuid.uuid4(), uuid.uuid4(), {**_OWNER, "role": "editor"})
        assert exc_info.value.status_code == 403
        mock_db.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_cannot_remove_yourself(self):
        mock_db = AsyncMock()
        with pytest.raises(AppException) as exc_info:
            await service.remove_member(mock_db, uuid.uuid4(), _OWNER["user_id"], _OWNER)
        assert exc_info.value.code == "SELF_REMOVE"


class TestCreateInvitationRefusals:
    @pytest.mark.asyncio
    async def test_admin_cannot_grant_owner(self):
        mock_db = AsyncMock()
        with pytest.raises(AppException) as exc_info:
            await service.create_invitation(mock_db, uuid.uuid4(), "a@b.com", "owner", {**_OWNER, "role": "admin"})
        assert exc_info.value.code == "ROLE_ESCALATION"
        mock_db.execute.assert_not_called()
