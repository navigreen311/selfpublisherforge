"""Pydantic request/response schemas for the admin module."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, computed_field

from app.schemas.common import PlanTier

# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


class UserListRequest(BaseModel):
    """Request parameters for listing users."""

    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0)
    search: str | None = None
    tier: PlanTier | None = None


class FeatureFlagUpdateRequest(BaseModel):
    """Request to update a feature flag."""

    enabled: bool
    description: str | None = Field(default=None, max_length=2000)


class FeatureFlagCreateRequest(BaseModel):
    """Request to create a feature flag."""

    key: str = Field(min_length=1, max_length=100)
    enabled: bool = False
    description: str | None = Field(default=None, max_length=2000)


class FeatureFlagOverrideRequest(BaseModel):
    """Request to set one organization's override of a flag."""

    enabled: bool


# ---------------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------------


class UserListItem(BaseModel):
    """User summary for admin list view."""

    id: UUID
    email: str
    name: str
    created_at: datetime
    tier: PlanTier
    is_active: bool


class UserListResponse(BaseModel):
    """Response containing list of users."""

    users: list[UserListItem]
    total: int


class FeatureFlag(BaseModel):
    """Feature flag details."""

    key: str
    enabled: bool
    description: str | None = None
    # org id (str) -> override value
    overrides: dict[str, bool] = Field(default_factory=dict)
    # False for a flag the code knows (with a default) that no admin has written yet
    persisted: bool = True

    @computed_field  # type: ignore[prop-decorator]
    @property
    def flag_key(self) -> str:
        """Alias of ``key`` (the name the admin tests and older clients use)."""
        return self.key


class FeatureFlagsResponse(BaseModel):
    """Response containing all feature flags."""

    flags: list[FeatureFlag]


# ---------------------------------------------------------------------------
# Platform Statistics
# ---------------------------------------------------------------------------


class PlatformStatsResponse(BaseModel):
    """Platform-wide statistics for admin dashboard."""

    users_total: int
    users_active_week: int
    organizations: int
    books: int
    ai_tasks_month: int
    tokens_month: int
    storage_used_bytes: int
    monthly_revenue: float


# ---------------------------------------------------------------------------
# Activity Log
# ---------------------------------------------------------------------------


class ActivityLogEntry(BaseModel):
    """One platform audit log row (``platform_audit_log``)."""

    id: UUID
    user_id: UUID | None = None
    user_name: str
    user_email: str
    org_id: UUID | None = None
    action: str
    resource_type: str | None
    resource_id: str | None
    details: dict | None
    ip_address: str | None = None
    created_at: datetime


class ActivityLogResponse(BaseModel):
    """Response containing activity log entries."""

    activities: list[ActivityLogEntry]
    total: int


class ActivityLogFilters(BaseModel):
    """Filters for activity log queries."""

    action: str | None = Field(default=None, max_length=100)
    resource_type: str | None = Field(default=None, max_length=100)
    org_id: UUID | None = None
    actor_user_id: UUID | None = None
    from_date: datetime | None = None
    to_date: datetime | None = None
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


# ---------------------------------------------------------------------------
# User Management
# ---------------------------------------------------------------------------


class AdminUserDetail(BaseModel):
    """Detailed user information for admin view."""

    id: UUID
    email: str
    name: str
    role: str
    status: str
    org_id: UUID
    org_name: str
    last_active: datetime | None
    books_count: int
    manuscripts_count: int
    ai_tasks_count: int
    permissions: list[str]


class InviteUserRequest(BaseModel):
    """Request to invite a new user."""

    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")
    role: str = "writer"
    message: str | None = Field(default=None, max_length=2000)
    # Organization to invite into; defaults to the platform admin's own org.
    org_id: UUID | None = None


class UpdateUserRequest(BaseModel):
    """Request to update user settings."""

    role: str | None = None
    status: str | None = None
    permissions: list[str] | None = None


# ---------------------------------------------------------------------------
# Organization Management
# ---------------------------------------------------------------------------


class AdminOrgDetail(BaseModel):
    """Detailed organization information for admin view."""

    id: UUID
    name: str
    slug: str
    plan_tier: str
    subscription_status: str | None = None
    owner_name: str
    member_count: int
    books_count: int
    projects_count: int = 0
    storage_used_bytes: int
    storage_limit_bytes: int
    feature_toggles: dict
    created_at: datetime


class UpdateOrgRequest(BaseModel):
    """Request to update organization settings."""

    name: str | None = None
    feature_toggles: dict | None = None


# ---------------------------------------------------------------------------
# Billing
# ---------------------------------------------------------------------------


class BillingOverview(BaseModel):
    """Billing overview for an organization."""

    org_id: UUID | None = None
    plan_tier: str = "free"
    plan_name: str
    plan_price: float
    subscription_status: str | None = None
    stripe_subscription_id: str | None = None
    has_stripe_customer: bool = False
    cancel_at_period_end: bool = False
    current_period_start: datetime | None = None
    next_billing: datetime | None
    usage: dict
    invoices: list[dict]


# ---------------------------------------------------------------------------
# Dead-letter queue (Q-04)
# ---------------------------------------------------------------------------


class DeadLetterItem(BaseModel):
    """One dead-lettered task or event; ``payload`` and ``error_message`` are redacted."""

    id: str
    source_type: str
    source_name: str
    payload: dict = Field(default_factory=dict)
    error_message: str = ""
    error_type: str = ""
    retry_count: int = 0
    max_retries: int = 0
    created_at: datetime
    org_id: str | None = None
    correlation_id: str | None = None
    status: str
    resolved_by: str | None = None
    resolved_at: datetime | None = None
    replay_task_id: str | None = None


class DeadLetterListResponse(BaseModel):
    """A page of dead letters, newest first."""

    items: list[DeadLetterItem]
    total: int
    limit: int
    offset: int
    status: str | None = None


class DeadLetterReplayResponse(BaseModel):
    """The replayed entry and the new task message it produced."""

    dead_letter: DeadLetterItem
    task_id: str | None
    idempotency_key: str
