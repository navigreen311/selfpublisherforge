"""SQLAlchemy model registry — import all models so Alembic can discover them."""

# Domain models (W02: Database Schema)
from app.models.agent import Agent as DomainAgent
from app.models.agent import AgentBudget as DomainAgentBudget
from app.models.agent import AgentTask as DomainAgentTask
from app.models.agent import AgentWorkflow as DomainAgentWorkflow
from app.models.agent import AuditTrail as DomainAuditTrail
from app.models.analytics import ABTestStatus, PortfolioMetric, ReportStatus
from app.models.audiobook import (
    AudiobookChapter,
    AudiobookGenerationJob,
    AudiobookProject,
    AudiobookPronunciation,
    AudiobookVoice,
)
from app.models.content import (
    Chapter,
    ChapterVersion,
    ContentAsset,
    EditorSettings,
    Manuscript,
    StyleProfile,
    WritingSession,
)
from app.models.market import CompetitorBook, CompetitorReview, MarketCategory, MarketKeyword, MarketSnapshot
from app.models.marketing import (
    ARCCampaign,
    ARCRecipient,
    EmailSequence,
    EmailTemplate,
    LaunchPhase,
    LaunchPlan,
    PhaseTask,
    SocialPost,
)
from app.models.organization import Invitation, Organization
from app.models.platform import PlatformAuditLog, PlatformEvent
from app.models.project import Book, BookVersion, PenName, Project, Series
from app.models.publishing import ComplianceScan, Listing, PublishingAccount, UploadValidation
from app.models.publishing import PricingRule as PublishingPricingRule
from app.models.user import ApiKey, OAuthAccount, User, UserSession

# Module-specific models
from app.modules.activity.models import ActivityLog
from app.modules.advertising.models import AdCreative, CampaignPerformance, KeywordBid
from app.modules.advertising.models import Campaign as AdCampaign
from app.modules.agent_system.models import Agent, AgentBudget, AgentTask, AgentWorkflow, AuditTrail
from app.modules.analytics.models import AnalyticsEvent, PortfolioMetricSnapshot, Report, RoyaltyRecord

# Imported for their side effect on Base.metadata: these modules declare tables
# that were missing from the barrel, so `alembic check` compared the database
# against an incomplete picture and autogenerate would have proposed dropping
# every table they own. The live specialty tables are mapped in
# `app.modules.specialty.models`; the duplicate `specialty_books/` tree was
# deleted under decision D-1 (2026-12-02).
from app.modules.audiobook import models as _audiobook_models  # noqa: F401
from app.modules.billing import models as _billing_models  # noqa: F401

# Platform-sprint modules (P-00). Each models.py was created empty and is
# imported here up front, so the package that fills it never edits this file.
from app.modules.bulk_ops import models as _bulk_ops_models  # noqa: F401
from app.modules.competitor_finder.models import (
    CompetitorAlert,
    CompetitorAnalysis,
    GapAnalysisResult,
    OpportunityBlueprint,
    WeaknessSignal,
)
from app.modules.cover_design.models import Cover, ExtractedProduct, KnowledgeClip
from app.modules.dictation.models import DictationCommand, DictationSession, DictationSettings
from app.modules.forecast import models as _forecast_models  # noqa: F401
from app.modules.knowledge_vault.models import KnowledgeEntry
from app.modules.notifications.models import Notification, NotificationPreference
from app.modules.pen_names import models as _pen_names_models  # noqa: F401
from app.modules.preferences import models as _preferences_models  # noqa: F401
from app.modules.pricing_automation.models import CompetitorPrice, PricingABTest, PricingRule, Promotion
from app.modules.privacy import models as _privacy_models  # noqa: F401
from app.modules.product_page_lab.models import ABTest
from app.modules.production_pipeline.models import Pipeline, PipelineTask, PipelineTemplate
from app.modules.proof_orders import models as _proof_orders_models  # noqa: F401
from app.modules.publishing_ops.models import ExportJob, FormattingTemplateModel
from app.modules.review_intelligence.models import BookReview, ReputationScore, ReviewAlert, ReviewVelocitySnapshot
from app.modules.reviews_public import models as _reviews_public_models  # noqa: F401
from app.modules.royalties import models as _royalties_models  # noqa: F401
from app.modules.series_analytics import models as _series_analytics_models  # noqa: F401
from app.modules.specialty.models import childrens as _specialty_models  # noqa: F401
from app.modules.tax import models as _tax_models  # noqa: F401
from app.modules.team import models as _team_models  # noqa: F401
from app.modules.webhooks import models as _webhooks_models  # noqa: F401

__all__ = [
    # Domain models
    "Invitation",
    "Organization",
    "PlatformAuditLog",
    "PlatformEvent",
    "User",
    "ApiKey",
    "UserSession",
    "OAuthAccount",
    "Project",
    "Book",
    "Series",
    "PenName",
    "BookVersion",
    "Manuscript",
    "Chapter",
    "ChapterVersion",
    "StyleProfile",
    "WritingSession",
    "EditorSettings",
    "ContentAsset",
    "MarketCategory",
    "MarketKeyword",
    "CompetitorBook",
    "CompetitorReview",
    "MarketSnapshot",
    "PublishingAccount",
    "Listing",
    "UploadValidation",
    "ComplianceScan",
    "PublishingPricingRule",
    "LaunchPlan",
    "LaunchPhase",
    "PhaseTask",
    "EmailSequence",
    "EmailTemplate",
    "SocialPost",
    "ARCCampaign",
    "ARCRecipient",
    "DomainAgent",
    "DomainAgentTask",
    "DomainAgentWorkflow",
    "DomainAgentBudget",
    "DomainAuditTrail",
    "PortfolioMetric",
    "ABTestStatus",
    "ReportStatus",
    # Module models
    "ActivityLog",
    "Notification",
    "NotificationPreference",
    "KnowledgeEntry",
    "Pipeline",
    "PipelineTask",
    "PipelineTemplate",
    "PricingRule",
    "CompetitorPrice",
    "Promotion",
    "PricingABTest",
    "ABTest",
    "Cover",
    "ExtractedProduct",
    "KnowledgeClip",
    "AdCampaign",
    "CampaignPerformance",
    "KeywordBid",
    "AdCreative",
    "Agent",
    "AgentTask",
    "AgentWorkflow",
    "AgentBudget",
    "AuditTrail",
    "AnalyticsEvent",
    "RoyaltyRecord",
    "PortfolioMetricSnapshot",
    "Report",
    "BookReview",
    "ReviewAlert",
    "ReviewVelocitySnapshot",
    "ReputationScore",
    "CompetitorAnalysis",
    "WeaknessSignal",
    "OpportunityBlueprint",
    "GapAnalysisResult",
    "CompetitorAlert",
    "ExportJob",
    "FormattingTemplateModel",
    "DictationSession",
    "DictationCommand",
    "DictationSettings",
    # Audiobook models
    "AudiobookVoice",
    "AudiobookProject",
    "AudiobookChapter",
    "AudiobookPronunciation",
    "AudiobookGenerationJob",
]
