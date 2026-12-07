"""P-23: every route, include and beat entry names something real.

Fails on main: TASK_ROUTES has ``app.tasks.ai_tasks.*``, ``email_tasks``,
``file_tasks`` and ``analytics_tasks`` patterns for modules that never
existed; beat schedules ``app.tasks.analytics.refresh_market_data``,
``...aggregate_daily_analytics``, ``...notifications.cleanup_stale_sessions``,
``...reset_usage_meters`` and seven entries whose names differ from the
registered task (``app.tasks.pricing_automation.*`` vs ``pricing.*``,
``app.tasks.marketing.*`` vs ``marketing.*``, ...); marketing and review
entries call org-scoped tasks without an org; ``notifications.deliver_deferred``
is not in the worker's include; no task declares a tenant scope (a blanket
bypass covers every task) and the privacy sweeps are not scheduled.
"""

from __future__ import annotations

import fnmatch
import importlib
import inspect

import pytest

from app.tasks import celery_app
from app.tasks.base import OrgScopedTask, SweepTask, iter_scope_errors
from app.tasks.config import PLATFORM_BEAT_ENTRIES, PLATFORM_TASK_MODULES, TASK_MODULES, TASK_ROUTES

# Tasks that touch no tenant data (pure computation, or an email to an
# address they are given) and therefore need no tenant scope. A tenant-table
# query in them would fail closed.
UNSCOPED_ALLOWLIST = {
    "notifications.send_email",  # SMTP/SendGrid only, no DB
    "notifications.batch_deliver",  # fan-out: enqueues create_in_app (org-scoped) + send_email
    "style_cloning.analyze_profile",  # NLP over the texts it is given, no DB
    "style_cloning.conformity_check",  # same
}


@pytest.fixture(scope="module")
def registry():
    celery_app.loader.import_default_modules()
    # Only the app's tasks: other test modules register probes (e.g. p00.test_probe)
    # on the same app, and xdist may run them first in this worker.
    return {
        n: t
        for n, t in celery_app.tasks.items()
        if not n.startswith("celery.") and str(getattr(t, "__module__", "")).startswith("app.")
    }


def _schedule():
    return celery_app.conf.beat_schedule


def test_every_include_module_imports():
    for module in [*TASK_MODULES, *PLATFORM_TASK_MODULES]:
        importlib.import_module(module)
    assert set(TASK_MODULES) <= set(celery_app.conf.include)


def test_deferred_notifications_task_is_included_and_routed(registry):
    assert "app.modules.notifications.tasks" in celery_app.conf.include
    assert "notifications.deliver_deferred" in registry
    route = celery_app.amqp.router.route({}, "notifications.deliver_deferred")
    assert route["queue"].name == "email_queue"


def test_every_route_names_a_registered_task(registry):
    for pattern in TASK_ROUTES:
        if any(ch in pattern for ch in "*?["):
            assert fnmatch.filter(registry, pattern), f"route {pattern!r} matches no registered task"
        else:
            assert pattern in registry, f"route {pattern!r} names no registered task"


def test_routed_queues_exist():
    queues = {q.name for q in celery_app.conf.task_queues}
    for pattern, route in TASK_ROUTES.items():
        assert route["queue"] in queues, pattern


def test_every_beat_entry_names_a_registered_task(registry):
    missing = {name: entry["task"] for name, entry in _schedule().items() if entry["task"] not in registry}
    assert missing == {}


def test_every_beat_entry_can_run_without_an_org(registry):
    """Beat sends no org: each scheduled task is a sweep (or needs no org)."""
    for name, entry in _schedule().items():
        task = registry[entry["task"]]
        assert isinstance(task, SweepTask), f"beat entry {name!r} -> {entry['task']} is not a SweepTask"
        sig = inspect.signature(task.run)
        bound = sig.bind_partial(*entry.get("args", ()), **entry.get("kwargs", {}))
        required = [
            p.name
            for p in sig.parameters.values()
            if p.default is inspect.Parameter.empty
            and p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
            and p.name not in bound.arguments
        ]
        assert required == [], f"beat entry {name!r} misses required arguments {required}"


def test_follow_up_beat_entries_are_scheduled():
    by_task = {entry["task"] for entry in _schedule().values()}
    assert {
        "privacy.erase",  # hourly erase sweep (P-12)
        "privacy.expire_exports",  # expired export bundles (P-12)
        "knowledge_vault.reindex_pending",  # outbox drain (P-15)
        "competitor_finder.check_competitor_alerts",  # P-18
        "agent_system.reset_daily_budgets",
        "agent_system.reset_monthly_budgets",
    } <= by_task
    assert PLATFORM_BEAT_ENTRIES["privacy-erase-sweep"][1]["schedule"] == 3600.0


def test_beat_schedule_does_not_depend_on_import_order():
    from app.tasks.scheduler import CELERY_BEAT_SCHEDULE

    importlib.import_module("app.tasks.analytics")
    assert _schedule()["daily-metric-aggregation"] == CELERY_BEAT_SCHEDULE["daily-metric-aggregation"]


def test_every_task_declares_its_tenant_scope(registry):
    unscoped = set(iter_scope_errors(registry))
    assert unscoped == UNSCOPED_ALLOWLIST


def test_org_scoped_tasks_take_an_org_argument(registry):
    for name, task in registry.items():
        if isinstance(task, OrgScopedTask):
            head = task.org_id_arg.split(".")[0]
            assert head in inspect.signature(task.run).parameters, name


def test_sweeps_carry_a_reason(registry):
    for name, task in registry.items():
        if isinstance(task, SweepTask):
            assert task.sweep_reason.strip(), name


def test_unscoped_tasks_query_no_tenant_table_without_an_org():
    """The blanket worker bypass is gone: a plain task gets no bypass."""
    from app.core.tenant import get_bypass_reason

    seen = []

    @celery_app.task(name="p23.registry.plain_probe")
    def plain_probe() -> None:
        seen.append(get_bypass_reason())

    plain_probe.apply()
    assert seen == [None]


def test_max_retries_are_bounded(registry):
    for name, task in registry.items():
        assert task._effective_max_retries() <= 10, name
