"""Celery application factory with enhanced routing, queues, and scheduling."""

from celery import Celery

from app.config import get_settings
from app.tasks.base import ReliableTask
from app.tasks.config import CELERY_CONFIG, TASK_MODULES, available_platform_task_modules, platform_beat_schedule
from app.tasks.scheduler import CELERY_BEAT_SCHEDULE

settings = get_settings()

celery_app = Celery(
    "selfpublisherforge",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    # Every task gets ReliableTask (retries, DLQ, idempotency) unless it names
    # a subclass (OrgScopedTask / SweepTask) as its base.
    task_cls=ReliableTask,
    include=[
        *TASK_MODULES,
        # Platform-sprint modules (webhooks, privacy, proof_orders), only
        # once they exist -- see app/tasks/config.py.
        *available_platform_task_modules(),
    ],
)

# Apply enhanced configuration (routing, queues, serialisation, etc.)
celery_app.conf.update(**CELERY_CONFIG)

# Register Celery Beat schedule
celery_app.conf.beat_schedule = {**CELERY_BEAT_SCHEDULE, **platform_beat_schedule()}


# ---------------------------------------------------------------------------
# Tenant guard (D-6) and reliability (P-23)
# ---------------------------------------------------------------------------
# There is no blanket worker bypass. Every task declares its scope through its
# base class (app/tasks/base.py): ``OrgScopedTask`` requires ``org_id`` and runs
# inside ``tenant_context(org_id)``; ``SweepTask`` crosses orgs inside a named
# ``tenant_bypass(reason)``. A task with neither has no tenant scope, so a
# tenant-table query in it fails closed. ``ReliableTask`` (the default class
# above) adds transient-only retries, dead-letter routing and idempotent
# redelivery to every task.
