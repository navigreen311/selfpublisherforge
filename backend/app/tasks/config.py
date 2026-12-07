"""Enhanced Celery configuration with task routing, priority queues, and retry policies."""

from kombu import Exchange, Queue

# ---------------------------------------------------------------------------
# Exchanges
# ---------------------------------------------------------------------------
default_exchange = Exchange("default", type="direct")
ai_exchange = Exchange("ai", type="direct")
email_exchange = Exchange("email", type="direct")
file_exchange = Exchange("file", type="direct")
analytics_exchange = Exchange("analytics", type="direct")
dlq_exchange = Exchange("dlq", type="direct")

# ---------------------------------------------------------------------------
# Priority Queues — Celery/Redis uses 0 (highest) to 9 (lowest)
# ---------------------------------------------------------------------------
PRIORITY_HIGH = 0
PRIORITY_DEFAULT = 5
PRIORITY_LOW = 9

# ---------------------------------------------------------------------------
# Queue Definitions
# ---------------------------------------------------------------------------
TASK_QUEUES = (
    Queue("default", default_exchange, routing_key="default", queue_arguments={"x-max-priority": 10}),
    Queue("ai_queue", ai_exchange, routing_key="ai", queue_arguments={"x-max-priority": 10}),
    Queue("email_queue", email_exchange, routing_key="email", queue_arguments={"x-max-priority": 10}),
    Queue("file_queue", file_exchange, routing_key="file", queue_arguments={"x-max-priority": 10}),
    Queue("analytics_queue", analytics_exchange, routing_key="analytics", queue_arguments={"x-max-priority": 10}),
    Queue("dead_letter_queue", dlq_exchange, routing_key="dlq"),
)

# ---------------------------------------------------------------------------
# Worker task modules (P-23: every entry must be an importable module)
# ---------------------------------------------------------------------------
TASK_MODULES = (
    "app.tasks.advertising",
    "app.tasks.agent_system",
    "app.tasks.analytics",
    "app.tasks.competitor_finder",
    "app.tasks.dead_letter",
    "app.tasks.knowledge_vault",
    "app.tasks.market_intelligence",
    "app.tasks.marketing",
    "app.tasks.notifications",
    "app.tasks.portfolio_economics",
    "app.tasks.pricing_automation",
    "app.tasks.production_pipeline",
    "app.tasks.publishing_ops",
    "app.tasks.review_intelligence",
    "app.tasks.style_cloning",
    "app.tasks.audiobook_tasks",
    "app.tasks.mastering_tasks",
    "app.tasks.specialty_tasks",
    "app.tasks.sweeps",  # P-23: per-org fan-out sweeps for beat
    "app.modules.notifications.tasks",  # P-08: notifications.deliver_deferred
)

# ---------------------------------------------------------------------------
# Routing Map — task name (or glob) -> queue
# ---------------------------------------------------------------------------
# Every key names a registered task, or is a glob that matches at least one
# (tests/unit/test_p23_task_registry.py checks). Unrouted tasks go to the
# default queue. The worker consumes every queue in TASK_QUEUES.
_AI = {"queue": "ai_queue", "routing_key": "ai"}
_EMAIL = {"queue": "email_queue", "routing_key": "email"}
_FILE = {"queue": "file_queue", "routing_key": "file"}
_ANALYTICS = {"queue": "analytics_queue", "routing_key": "analytics"}
_DEFAULT = {"queue": "default", "routing_key": "default"}

TASK_ROUTES = {
    # LLM / generation workloads
    "agent_system.execute_task": _AI,
    "agent_system.execute_workflow": _AI,
    "style_cloning.*": _AI,
    "marketing.generate_launch_plan_async": _AI,
    "app.tasks.audiobook_tasks.*": _AI,
    "app.tasks.specialty_tasks.*": _AI,
    "mastering.*": _FILE,
    # Q-02: audio assembly + upload is file work (an exact name beats the glob above)
    "app.tasks.audiobook_tasks.export_audiobook": _FILE,
    # Email / notification delivery
    "notifications.*": _EMAIL,
    "marketing.send_*": _EMAIL,
    # Analytics and market data
    "analytics.*": _ANALYTICS,
    "app.tasks.market_intelligence.*": _ANALYTICS,
    "review_intelligence.*": _ANALYTICS,
    "competitor_finder.*": _ANALYTICS,
    "portfolio_economics.*": _ANALYTICS,
    "app.tasks.advertising.*": _DEFAULT,
    # Platform sprint (P-00 contract names): a package defines its task with
    # exactly this ``name=``.
    "webhooks.deliver": _DEFAULT,  # P-06
    "publishing.finalize_export": _FILE,  # P-03
    "analytics.import_royalties": _ANALYTICS,  # P-05
    "privacy.export": _FILE,  # P-12
    "privacy.erase": _DEFAULT,  # P-12
    "proof_orders.poll": _DEFAULT,  # P-11
}

# ---------------------------------------------------------------------------
# Platform-sprint task modules and beat entries (P-00)
# ---------------------------------------------------------------------------
# New task modules the packages will create. They are added to the worker's
# ``include`` list only once the module exists, so a worker built from a tree
# where a package has not merged yet still imports cleanly (a missing module
# in Celery's ``include`` aborts worker start-up with ImportError).
PLATFORM_TASK_MODULES = (
    "app.tasks.webhooks",  # P-06: webhooks.deliver
    "app.tasks.privacy",  # P-12: privacy.export, privacy.erase
    "app.tasks.proof_orders",  # P-11: proof_orders.poll
)

# Periodic entries for those tasks, keyed by the module that defines the
# task. An entry is scheduled only when its module exists, for the same
# reason: beat would otherwise publish a task no worker has registered.
#   webhooks.deliver with no arguments = sweep the platform_events outbox and
#   deliver what is due (retries included); P-06 defines that contract.
#   proof_orders.poll = poll the print vendor for order status changes.
#   privacy.erase with no arguments = erase every request whose grace period
#   has ended (catches a lost delayed message); privacy.expire_exports =
#   delete export bundles past their TTL.
PLATFORM_BEAT_ENTRIES: dict[str, tuple[str, dict]] = {
    "webhooks-deliver-sweep": (
        "app.tasks.webhooks",
        {"task": "webhooks.deliver", "schedule": 60.0, "options": {"queue": "default"}},
    ),
    "proof-orders-poll": (
        "app.tasks.proof_orders",
        {"task": "proof_orders.poll", "schedule": 15 * 60.0, "options": {"queue": "default"}},
    ),
    "privacy-erase-sweep": (
        "app.tasks.privacy",
        {"task": "privacy.erase", "schedule": 60 * 60.0, "options": {"queue": "default"}},
    ),
    "privacy-expire-exports-sweep": (
        "app.tasks.privacy",
        {"task": "privacy.expire_exports", "schedule": 60 * 60.0, "options": {"queue": "default"}},
    ),
}


def _module_exists(name: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def available_platform_task_modules() -> list[str]:
    """The platform-sprint task modules that exist in this tree."""
    return [m for m in PLATFORM_TASK_MODULES if _module_exists(m)]


def platform_beat_schedule() -> dict[str, dict]:
    """Beat entries whose task module exists in this tree."""
    return {name: dict(entry) for name, (module, entry) in PLATFORM_BEAT_ENTRIES.items() if _module_exists(module)}


# ---------------------------------------------------------------------------
# Retry Policies per task-type prefix
# ---------------------------------------------------------------------------
RETRY_POLICIES = {
    "ai_tasks": {
        "max_retries": 3,
        "retry_backoff": True,
        "retry_backoff_max": 600,  # 10 min ceiling
        "retry_jitter": True,
    },
    "email_tasks": {
        "max_retries": 5,
        "retry_backoff": True,
        "retry_backoff_max": 300,
        "retry_jitter": True,
    },
    "file_tasks": {
        "max_retries": 3,
        "retry_backoff": True,
        "retry_backoff_max": 120,
        "retry_jitter": False,
    },
    "analytics_tasks": {
        "max_retries": 2,
        "retry_backoff": True,
        "retry_backoff_max": 60,
        "retry_jitter": False,
    },
    "default": {
        "max_retries": 3,
        "retry_backoff": True,
        "retry_backoff_max": 300,
        "retry_jitter": True,
    },
}


def get_retry_policy(task_name: str) -> dict:
    """Resolve the retry policy for a given fully-qualified task name."""
    for prefix, policy in RETRY_POLICIES.items():
        if prefix != "default" and prefix in task_name:
            return policy
    return RETRY_POLICIES["default"]


# ---------------------------------------------------------------------------
# Celery Configuration dict — applied to the Celery app at startup
# ---------------------------------------------------------------------------
CELERY_CONFIG = {
    # Serialization
    "task_serializer": "json",
    "accept_content": ["json"],
    "result_serializer": "json",
    # Timezone
    "timezone": "UTC",
    "enable_utc": True,
    # Task tracking
    "task_track_started": True,
    "task_time_limit": 3600,
    "task_soft_time_limit": 3300,
    # Worker tuning
    "worker_prefetch_multiplier": 1,
    "worker_max_tasks_per_child": 1000,
    # Queues & routing
    "task_queues": TASK_QUEUES,
    "task_routes": TASK_ROUTES,
    "task_default_queue": "default",
    "task_default_exchange": "default",
    "task_default_routing_key": "default",
    # Result backend
    "result_expires": 86400,  # 24 hours
    "result_extended": True,
    # Late acks — only ack after task completes (avoid lost tasks)
    "task_acks_late": True,
    "task_reject_on_worker_lost": True,
    # Default retry
    "task_default_retry_delay": 60,
}
