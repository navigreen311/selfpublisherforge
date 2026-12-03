"""Celery application factory with enhanced routing, queues, and scheduling."""

from celery import Celery

from app.config import get_settings
from app.tasks.config import CELERY_CONFIG, available_platform_task_modules, platform_beat_schedule
from app.tasks.scheduler import CELERY_BEAT_SCHEDULE

settings = get_settings()

celery_app = Celery(
    "selfpublisherforge",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    include=[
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
# Tenant guard (D-6): every task runs inside an explicit, logged bypass.
# ---------------------------------------------------------------------------
# Tasks have no request and therefore no org context, and most of them sweep
# every organization (beat jobs) or receive an org id as an argument and
# filter by it explicitly. Without this, the guard would refuse every
# tenant-table query a worker makes. A task that acts for exactly one org may
# narrow itself further with ``tenant_context(org_id)``.
import contextlib  # noqa: E402

from celery.signals import task_postrun, task_prerun  # noqa: E402

_task_bypass_tokens: dict[str, object] = {}


@task_prerun.connect
def _enter_task_tenant_bypass(task_id=None, task=None, **_kwargs):  # type: ignore[no-untyped-def]
    from app.core.tenant import enter_bypass

    if task_id is not None:
        name = getattr(task, "name", "unknown")
        _task_bypass_tokens[task_id] = enter_bypass(f"celery task {name}")


@task_postrun.connect
def _exit_task_tenant_bypass(task_id=None, **_kwargs):  # type: ignore[no-untyped-def]
    from app.core.tenant import reset_tenant_state

    token = _task_bypass_tokens.pop(task_id, None) if task_id is not None else None
    if token is not None:
        # ValueError: the token was created in a different context (e.g. a
        # thread pool); there is nothing to undo in this one.
        with contextlib.suppress(ValueError):
            reset_tenant_state(token)  # type: ignore[arg-type]
