"""Celery Beat schedule — periodic task definitions.

Every ``task`` here is the registered name of a task that exists and can run
with the arguments given (tests/unit/test_p23_task_registry.py imports each
one). Beat sends no org, so every entry is a ``SweepTask``: tasks that act
for one organization are reached through the fan-out sweeps in
``app/tasks/sweeps.py``. Entries for the platform-sprint task modules
(webhooks, privacy, proof orders) live in ``app/tasks/config.py``.

Removed in P-23 (they named tasks that never existed, so beat published
messages no worker could run): ``app.tasks.analytics.refresh_market_data``
(market data is refreshed by ``market-refresh-categories``),
``app.tasks.analytics.aggregate_daily_analytics`` and
``...aggregate_daily_metrics`` (both are ``analytics.daily_metric_aggregation``),
``app.tasks.notifications.cleanup_stale_sessions`` and
``app.tasks.analytics.reset_usage_meters`` (no such jobs exist).
"""

from celery.schedules import crontab, schedule

# ---------------------------------------------------------------------------
# Beat Schedule
# ---------------------------------------------------------------------------
CELERY_BEAT_SCHEDULE = {
    # ------------------------------------------------------------------
    # Analytics — daily portfolio snapshots for every org at 02:30 UTC
    # ------------------------------------------------------------------
    "daily-metric-aggregation": {
        "task": "analytics.daily_metric_aggregation",
        "schedule": crontab(hour=2, minute=30),
        "options": {"queue": "analytics_queue"},
    },
    # ------------------------------------------------------------------
    # Agent budgets — reset daily counters at midnight, monthly on the 1st
    # ------------------------------------------------------------------
    "agent-budgets-daily-reset": {
        "task": "agent_system.reset_daily_budgets",
        "schedule": crontab(hour=0, minute=0),
        "options": {"queue": "default"},
    },
    "agent-budgets-monthly-reset": {
        "task": "agent_system.reset_monthly_budgets",
        "schedule": crontab(day_of_month=1, hour=0, minute=5),
        "options": {"queue": "default"},
    },
    # ------------------------------------------------------------------
    # Market Intelligence — refresh categories, BSR history, snapshots
    # ------------------------------------------------------------------
    "market-refresh-categories": {
        "task": "app.tasks.market_intelligence.refresh_category_data",
        "schedule": crontab(hour=1, minute=0),
        "options": {"queue": "analytics_queue"},
    },
    "market-update-bsr-history": {
        "task": "app.tasks.market_intelligence.update_bsr_history",
        "schedule": schedule(run_every=4 * 60 * 60),
        "options": {"queue": "analytics_queue"},
    },
    "market-generate-snapshot": {
        "task": "app.tasks.market_intelligence.generate_market_snapshot",
        "schedule": crontab(hour=6, minute=0),
        "options": {"queue": "analytics_queue"},
    },
    # ------------------------------------------------------------------
    # Production Pipeline — deadline check every hour
    # ------------------------------------------------------------------
    "pipeline-deadline-check": {
        "task": "production_pipeline.check_deadlines",
        "schedule": crontab(minute=0),
        "options": {"queue": "default"},
    },
    # ------------------------------------------------------------------
    # Pricing Automation — promotions lifecycle every 15 min
    # ------------------------------------------------------------------
    "activate-scheduled-promotions": {
        "task": "pricing.activate_scheduled_promotions",
        "schedule": schedule(run_every=15 * 60),
        "options": {"queue": "default"},
    },
    "complete-expired-promotions": {
        "task": "pricing.complete_expired_promotions",
        "schedule": schedule(run_every=15 * 60),
        "options": {"queue": "default"},
    },
    # ------------------------------------------------------------------
    # Competitor Finder — alerts every hour (P-18)
    # ------------------------------------------------------------------
    "check-competitor-alerts-hourly": {
        "task": "competitor_finder.check_competitor_alerts",
        "schedule": crontab(minute=0),
        "options": {"queue": "analytics_queue"},
    },
    # ------------------------------------------------------------------
    # Knowledge vault — drain the reindex outbox every 5 minutes (P-15)
    # ------------------------------------------------------------------
    "knowledge-vault-reindex-pending": {
        "task": "knowledge_vault.reindex_pending",
        "schedule": schedule(run_every=5 * 60),
        "options": {"queue": "default"},
    },
    # ------------------------------------------------------------------
    # Marketing — emails, social posts, ARC follow-ups (fan out per org)
    # ------------------------------------------------------------------
    "marketing-send-scheduled-emails": {
        "task": "sweeps.marketing_scheduled_emails",
        "schedule": crontab(minute=0),
        "options": {"queue": "default"},
    },
    "marketing-social-post-reminders": {
        "task": "sweeps.marketing_social_post_reminders",
        "schedule": schedule(run_every=6 * 60 * 60),
        "options": {"queue": "default"},
    },
    "marketing-arc-follow-ups": {
        "task": "sweeps.marketing_arc_follow_ups",
        "schedule": crontab(hour=10, minute=0),
        "options": {"queue": "default"},
    },
    # ------------------------------------------------------------------
    # Advertising — performance sync, bid optimization, budget alerts
    # ------------------------------------------------------------------
    "sync-ad-performance-hourly": {
        "task": "app.tasks.advertising.sync_performance",
        "schedule": crontab(minute=0),
        "options": {"queue": "default"},
    },
    "auto-optimize-bids-daily": {
        "task": "app.tasks.advertising.auto_optimize",
        "schedule": crontab(hour=4, minute=0),
        "options": {"queue": "default"},
    },
    "check-budget-alerts-every-4h": {
        "task": "app.tasks.advertising.budget_alerts",
        "schedule": schedule(run_every=4 * 60 * 60),
        "options": {"queue": "default"},
    },
    # ------------------------------------------------------------------
    # Review Intelligence — analyze pending reviews, velocity snapshots
    # (fan out per org / per book)
    # ------------------------------------------------------------------
    "review-analyze-pending-hourly": {
        "task": "sweeps.review_analyze_pending",
        "schedule": crontab(minute=30),
        "options": {"queue": "default"},
    },
    "review-velocity-snapshots-daily": {
        "task": "sweeps.review_velocity_snapshots",
        "schedule": crontab(hour=5, minute=0),
        "options": {"queue": "default"},
    },
}
