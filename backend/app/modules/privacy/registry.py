"""The personal-data inventory: which tables hold data about a user, and what
export and erasure do with each of them.

This registry is the single source of truth for both operations. The export
reads exactly the ``export_fields`` listed here (read-only queries); erasure
applies exactly the ``on_erasure`` action listed here. A table that is not in
the registry is neither exported nor touched. ``tests/unit/test_p12_privacy_registry.py``
fails if an entry names a column that does not exist, and if a column that
references ``users.id`` appears on a model the registry does not list.

Erasure policy (right to be forgotten)
--------------------------------------
* **The person is pseudonymised, not deleted.** The ``users`` row stays, with
  name and e-mail replaced by a deterministic tombstone
  (``erased-<hmac>@erased.invalid``), a password nobody knows, ``is_active``
  false, ``deleted_at`` set, and every profile, MFA and token field cleared.
  Keeping the row keeps every foreign key and every audit reference valid.
* **The platform audit log is never modified.** ``platform_audit_log`` is
  append-only and hash-chained; its rows keep the user's id, which now points
  at the tombstone. The agent ``audit_trail`` and the emergency-stop record
  (``agent_org_controls``) are kept for the same reason.
* **Personal rows are deleted**: notifications, notification and editor
  preferences, dictation settings, linked OAuth accounts (they hold provider
  tokens and e-mail), and pending invitations sent to the user's address.
* **Credentials are revoked**: every login session (and its IP/user-agent
  cleared), every refresh token, every API key the user created (metadata is
  kept so org admins can see a key existed; the hash was never exportable).
* **Content the org owns stays with the org.** Books, chapters, campaigns,
  launch plans and agent work were made for the organization and remain
  there. Where a row attributes it to the person through a nullable column
  (book and chapter versions, audiobook projects, reports, review alerts,
  compliance reviews, activity entries) the attribution is removed
  (``detach``). Where the column is NOT NULL (marketing ``created_by``, agent
  tasks/workflows, cover generation jobs, writing sessions) the row stays
  linked to the tombstone id, which no longer identifies anyone (``keep``).
* **Dictation recordings**: the link to the audio recording is removed (a
  voice is personal data); the transcript text is manuscript content and stays.
  Before the link is cleared, the audio object itself is deleted from the
  platform bucket (``service._erase_dictation_audio``, Q-04); if storage is
  down the erasure fails and is retried rather than orphaning the recording.

Not in the registry (personal data with no link to a user account)
------------------------------------------------------------------
Free-text names that describe *other people* or a pen name rather than an
account: ``arc_recipients`` (name, e-mail of ARC readers),
``competitor_reviews.reviewer_name``, ``book_reviews.reviewer_name``/
``reviewer_profile_url``, the ``author`` columns on books, covers, audiobooks
and specialty books, ``pen_names.name``, ``organizations.name``, and
marketing e-mail bodies. They cannot be attributed to a user id, so neither
export nor erasure can find them; they are listed in the P-12 PR.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from app.models.audiobook import AudiobookProject
from app.models.content import ChapterVersion, EditorSettings, WritingSession
from app.models.dictation import DictationSession
from app.models.marketing import ARCCampaign, EmailSequence, LaunchPlan, SocialPost
from app.models.organization import Invitation
from app.models.platform import PlatformAuditLog
from app.models.project import BookVersion
from app.models.publishing import ComplianceScan
from app.models.user import ApiKey, OAuthAccount, RefreshToken, User, UserSession
from app.modules.activity.models import ActivityLog
from app.modules.agent_system.models import AgentOrgControl, AgentTask, AgentWorkflow, AuditTrail
from app.modules.analytics.models import AnalyticsEvent, Report
from app.modules.cover_design.models import GenerationJob
from app.modules.dictation.models import DictationSettings
from app.modules.notifications.models import Notification, NotificationPreference
from app.modules.preferences.models import Favorite, UserPreference
from app.modules.privacy.models import PrivacyRequest
from app.modules.production_pipeline.models import PipelineActivity
from app.modules.review_intelligence.models import ReviewAlert
from app.modules.settings.integrations.models import IntegrationConnection
from app.modules.tax.models import TaxExpense
from app.modules.team.models import TeamInvitation
from app.modules.webhooks.models import WebhookEndpoint

ErasureAction = Literal["pseudonymise", "delete", "revoke", "anonymise", "detach", "keep"]


class _Now:
    """Sentinel: replaced by the erasure timestamp when the action runs."""

    def __repr__(self) -> str:
        return "NOW"


NOW = _Now()


@dataclass(frozen=True, slots=True)
class InventoryEntry:
    key: str  # section name in the export bundle (``<key>.json``)
    model: type[Any]
    user_column: str  # the column that holds the user's id
    export_fields: tuple[str, ...]
    on_erasure: ErasureAction
    # Column -> value for "revoke"/"anonymise" (``NOW`` = the erasure time).
    values: Mapping[str, Any] = field(default_factory=dict)
    note: str = ""

    @property
    def table(self) -> str:
        return str(self.model.__tablename__)


_T = ("id", "created_at")

INVENTORY: tuple[InventoryEntry, ...] = (
    # ---- the account itself ------------------------------------------------
    InventoryEntry(
        "profile",
        User,
        "id",
        (
            "id",
            "org_id",
            "email",
            "name",
            "role",
            "avatar_url",
            "is_active",
            "preferences",
            "onboarding_state",
            "email_verified",
            "email_verified_at",
            "mfa_enabled",
            "created_at",
            "updated_at",
        ),
        "pseudonymise",
        note="Name and e-mail replaced by a tombstone; password unusable; profile, MFA and token fields cleared.",
    ),
    InventoryEntry(
        "sessions",
        UserSession,
        "user_id",
        ("id", "created_at", "last_active_at", "expires_at", "revoked_at", "ip_address", "user_agent", "device_info"),
        "anonymise",
        {"revoked_at": NOW, "ip_address": None, "user_agent": None, "device_info": None},
        "Login history. Every session is revoked and its IP address and device details cleared.",
    ),
    InventoryEntry(
        "refresh_tokens",
        RefreshToken,
        "user_id",
        ("id", "created_at", "expires_at", "revoked"),
        "revoke",
        {"revoked": True},
        "Token hashes are never exported.",
    ),
    InventoryEntry(
        "linked_accounts",
        OAuthAccount,
        "user_id",
        ("id", "provider", "provider_email", "created_at"),
        "delete",
        note="Provider access/refresh tokens are never exported; the link is deleted on erasure.",
    ),
    InventoryEntry(
        "api_keys",
        ApiKey,
        "created_by",
        ("id", "name", "prefix", "scopes", "is_active", "last_used_at", "expires_at", "created_at"),
        "revoke",
        {"is_active": False},
        "Metadata only; the key hash is never exported. Keys are deactivated on erasure.",
    ),
    InventoryEntry(
        "api_keys_legacy_owner",
        ApiKey,
        "user_id",
        ("id", "name", "prefix", "is_active", "created_at"),
        "revoke",
        {"is_active": False},
        "The superseded api_keys.user_id column (see app/models/user.py); revoked like created_by.",
    ),
    InventoryEntry(
        "privacy_requests",
        PrivacyRequest,
        "user_id",
        ("id", "kind", "status", "scheduled_for", "completed_at", "cancelled_at", "expires_at", "created_at"),
        "keep",
        note="The record of this erasure itself.",
    ),
    # ---- personal preferences and inbox -------------------------------------
    InventoryEntry(
        "notifications",
        Notification,
        "user_id",
        ("id", "type", "title", "message", "data", "read_at", "created_at"),
        "delete",
    ),
    InventoryEntry(
        "notification_preferences",
        NotificationPreference,
        "user_id",
        ("id", "channel", "category", "enabled", "preferences", "quiet_hours_start", "quiet_hours_end"),
        "delete",
    ),
    InventoryEntry(
        "editor_settings",
        EditorSettings,
        "user_id",
        (
            "id",
            "font_family",
            "font_size",
            "theme",
            "line_height",
            "show_ai_panel",
            "show_chapter_panel",
            "tone_preference",
            "length_preference",
            "auto_save_interval_seconds",
            "daily_word_goal",
        ),
        "delete",
    ),
    InventoryEntry(
        "dictation_settings",
        DictationSettings,
        "user_id",
        ("id", "auto_punctuation", "voice_language", "noise_cancellation", "auto_save_interval_seconds"),
        "delete",
    ),
    InventoryEntry(
        "invitations_sent",
        Invitation,
        "invited_by",
        ("id", "email", "role", "status", "expires_at", "created_at"),
        "detach",
        note="Invitations this user sent stay with the org without the sender. "
        "Invitations addressed to the user's e-mail are deleted.",
    ),
    # ---- content the user authored (owned by the org) -----------------------
    InventoryEntry(
        "dictation_sessions",
        DictationSession,
        "user_id",
        (
            "id",
            "title",
            "book_id",
            "chapter_id",
            "project_id",
            "status",
            "duration_seconds",
            "words_dictated",
            "raw_transcript",
            "refined_text",
            "language",
            "created_at",
            "ended_at",
        ),
        "anonymise",
        {"audio_recording_url": None},
        "Transcripts are manuscript content and stay with the org; the voice recording link is removed.",
    ),
    InventoryEntry(
        "writing_sessions",
        WritingSession,
        "user_id",
        (
            "id",
            "manuscript_id",
            "book_id",
            "chapter_id",
            "words_written",
            "duration_seconds",
            "ai_assists_used",
            "started_at",
            "ended_at",
        ),
        "keep",
        note="Writing statistics; stay linked to the tombstone (NOT NULL).",
    ),
    InventoryEntry(
        "book_versions",
        BookVersion,
        "created_by",
        ("id", "book_id", "version_number", "changelog", "manuscript_url", "created_at"),
        "detach",
        note="Book versions stay with the org; the author attribution is removed.",
    ),
    InventoryEntry(
        "chapter_versions",
        ChapterVersion,
        "created_by",
        ("id", "chapter_id", "word_count", "content", "created_at"),
        "detach",
        note="Chapter text stays with the org; the author attribution is removed.",
    ),
    InventoryEntry(
        "audiobook_projects",
        AudiobookProject,
        "created_by",
        ("id", "book_id", "title", "status", "created_at"),
        "detach",
    ),
    InventoryEntry("arc_campaigns", ARCCampaign, "created_by", (*_T, "name", "status"), "keep"),
    InventoryEntry("email_sequences", EmailSequence, "created_by", (*_T, "name", "status"), "keep"),
    InventoryEntry("launch_plans", LaunchPlan, "created_by", (*_T, "title", "status"), "keep"),
    InventoryEntry("social_posts", SocialPost, "created_by", (*_T, "platform", "content", "status"), "keep"),
    InventoryEntry("agent_tasks_created", AgentTask, "created_by", (*_T, "title", "status"), "keep"),
    InventoryEntry("agent_tasks_approved", AgentTask, "approved_by", (*_T, "title", "approved_at"), "detach"),
    InventoryEntry("agent_workflows", AgentWorkflow, "created_by", (*_T, "name", "status"), "keep"),
    InventoryEntry("cover_generation_jobs", GenerationJob, "user_id", (*_T, "status", "completed_at"), "keep"),
    InventoryEntry("reports", Report, "generated_by", (*_T, "title", "report_type", "generated_at"), "detach"),
    InventoryEntry("review_alerts", ReviewAlert, "acknowledged_by", (*_T, "title", "acknowledged_at"), "detach"),
    InventoryEntry("compliance_reviews", ComplianceScan, "reviewed_by", (*_T, "book_id", "scan_type"), "detach"),
    # ---- activity and audit -------------------------------------------------
    InventoryEntry(
        "activity",
        ActivityLog,
        "user_id",
        ("id", "action", "description", "resource_type", "resource_id", "activity_metadata", "created_at"),
        "detach",
    ),
    InventoryEntry(
        "pipeline_activity",
        PipelineActivity,
        "user_id",
        ("id", "pipeline_id", "task_id", "action", "created_at"),
        "detach",
    ),
    InventoryEntry(
        "analytics_events",
        AnalyticsEvent,
        "actor_id",
        ("id", "event_type", "entity_type", "entity_id", "occurred_at"),
        "detach",
    ),
    InventoryEntry(
        "audit_log",
        PlatformAuditLog,
        "actor_user_id",
        ("seq", "org_id", "action", "target_type", "target_id", "metadata_", "ip", "created_at"),
        "keep",
        note="Append-only and hash-chained: never modified. Rows keep the (now tombstoned) user id.",
    ),
    InventoryEntry(
        "agent_audit_trail",
        AuditTrail,
        "actor_id",
        ("id", "action", "resource_type", "resource_id", "created_at"),
        "keep",
        note="Agent audit trail: preserved like the platform audit log.",
    ),
    InventoryEntry("emergency_stops", AgentOrgControl, "stopped_by", ("org_id", "stopped_at"), "keep"),
    InventoryEntry("emergency_resumes", AgentOrgControl, "resumed_by", ("org_id", "resumed_at"), "keep"),
    # P-22: the user's own settings and pins go; the org keeps its integrations.
    InventoryEntry(
        "user_preferences",
        UserPreference,
        "user_id",
        (*_T, "theme", "language", "default_landing_page", "date_format"),
        "delete",
    ),
    InventoryEntry("favorites", Favorite, "user_id", (*_T, "item_type", "item_id", "label"), "delete"),
    InventoryEntry("integration_connections", IntegrationConnection, "connected_by", (*_T, "provider"), "detach"),
    # Org records that name the user as the actor: the org keeps them, the link goes.
    InventoryEntry("team_invitations_sent", TeamInvitation, "invited_by", (*_T, "email", "role", "status"), "detach"),
    InventoryEntry("team_invitations_accepted", TeamInvitation, "accepted_by", (*_T, "accepted_at"), "detach"),
    InventoryEntry("team_invitations_revoked", TeamInvitation, "revoked_by", (*_T, "status"), "detach"),
    InventoryEntry("webhook_endpoints", WebhookEndpoint, "created_by", (*_T, "url", "description"), "detach"),
    InventoryEntry("tax_expenses", TaxExpense, "created_by", (*_T, "category", "amount", "expense_date"), "detach"),
)

# Profile fields cleared on erasure (in addition to the tombstone name/e-mail).
USER_CLEARED_FIELDS: dict[str, Any] = {
    "avatar_url": None,
    "preferences": None,
    "onboarding_state": None,
    "email_verify_token": None,
    "email_verify_expires": None,
    "password_reset_token": None,
    "password_reset_expires": None,
    "mfa_enabled": False,
    "mfa_secret": None,
    "mfa_backup_codes": None,
    "is_active": False,
}

TOMBSTONE_NAME = "Erased user"
TOMBSTONE_DOMAIN = "erased.invalid"


def describe_inventory() -> list[dict[str, Any]]:
    """The registry as plain data (shown on the privacy page and in the bundle)."""
    return [
        {
            "section": e.key,
            "table": e.table,
            "user_column": e.user_column,
            "fields": [f.rstrip("_") for f in e.export_fields],
            "on_erasure": e.on_erasure,
            "note": e.note,
        }
        for e in INVENTORY
    ]


__all__ = [
    "INVENTORY",
    "NOW",
    "TOMBSTONE_DOMAIN",
    "TOMBSTONE_NAME",
    "USER_CLEARED_FIELDS",
    "ErasureAction",
    "InventoryEntry",
    "describe_inventory",
]
