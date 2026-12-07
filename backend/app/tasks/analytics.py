"""Celery tasks for analytics background processing.

Tasks:
  - daily_metric_aggregation: Computes and stores daily portfolio metric snapshots
  - scheduled_report_generation: Generates scheduled/queued reports
  - royalty_sync: Pulls last month's royalties from connected vendor APIs (IngramSpark, D2D)
  - import_royalties (analytics.import_royalties): Imports one royalty CSV in the background

Time limit strategy
-------------------
Each task declares explicit ``soft_time_limit`` and ``time_limit`` values
(in seconds) based on expected workload:
  - Quick   (notifications, status updates):   soft=60,   hard=120
  - Medium  (API calls, data sync):            soft=300,  hard=600
  - Long    (bulk imports, report generation):  soft=1800, hard=3600
  - V. Long (full analytics aggregation):       soft=3300, hard=3600
Global defaults in config.py are 3300/3600 but per-task limits take precedence.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import httpx
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy.exc import SQLAlchemyError

from app.database import async_session
from app.tasks import celery_app
from app.tasks.base import OrgScopedTask, SweepTask

logger = logging.getLogger(__name__)

# Mapping from PublishingPlatform enum values to analytics Platform enum values.
# The publishing module uses "ingramspark" / "d2d" while the analytics module
# uses "ingram_spark" / "draft2digital".
_PUBLISHING_TO_ANALYTICS_PLATFORM: dict[str, str] = {
    "kdp": "kdp",
    "ingramspark": "ingram_spark",
    "d2d": "draft2digital",
    "acx": "other",
}


def _run_async(coro):
    """Run an async coroutine from synchronous Celery task context."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@celery_app.task(
    name="analytics.daily_metric_aggregation",
    base=SweepTask,
    sweep_reason="daily portfolio snapshots for every org with royalty data",
    bind=True,
    max_retries=3,
    default_retry_delay=300,
    soft_time_limit=3300,
    time_limit=3600,
)
def daily_metric_aggregation(self, org_id: str | None = None) -> dict[str, Any]:
    """Compute and store daily portfolio metric snapshots.

    If org_id is provided, only aggregates for that org.
    Otherwise, aggregates for all active organizations.
    """
    logger.info("Starting daily metric aggregation (org_id=%s)", org_id)

    async def _aggregate():
        from sqlalchemy import func, select

        from app.modules.analytics.aggregator import save_portfolio_snapshot
        from app.modules.analytics.metrics import compute_portfolio_metrics
        from app.modules.analytics.models import RoyaltyRecord

        async with async_session() as db:
            try:
                if org_id:
                    org_ids = [UUID(org_id)]
                else:
                    # Get all distinct org_ids from royalty records
                    query = select(func.distinct(RoyaltyRecord.org_id)).where(RoyaltyRecord.deleted_at.is_(None))
                    result = await db.execute(query)
                    org_ids = [row[0] for row in result.all()]

                now = datetime.now(UTC)
                snapshots_created = 0

                for oid in org_ids:
                    try:
                        metrics = await compute_portfolio_metrics(db, oid, as_of=now)
                        await save_portfolio_snapshot(
                            db,
                            oid,
                            snapshot_date=now,
                            metrics_data={
                                "total_books": metrics.total_books,
                                "total_revenue": str(metrics.total_revenue),
                                "total_units_sold": metrics.total_units_sold,
                                "total_expenses": str(metrics.total_expenses),
                                "net_profit": str(metrics.net_profit),
                                "avg_roi": str(metrics.avg_roi),
                                "platform_breakdown": {k: str(v) for k, v in metrics.platform_breakdown.items()},
                                "format_breakdown": metrics.format_breakdown,
                                "top_books": metrics.top_books,
                            },
                        )
                        snapshots_created += 1
                    except (ValueError, TypeError, KeyError) as exc:
                        logger.exception("Failed to aggregate metrics for org %s: %s", oid, exc)

                await db.commit()
                return {"snapshots_created": snapshots_created, "org_count": len(org_ids)}

            except (SQLAlchemyError, ValueError, TypeError, KeyError) as exc:
                logger.error("DB error during daily metric aggregation: %s", exc, exc_info=True)
                await db.rollback()
                raise

    try:
        result = _run_async(_aggregate())
        logger.info("Daily metric aggregation complete: %s", result)
        return cast("dict[str, Any]", result)
    except SoftTimeLimitExceeded:
        logger.warning("Task %s hit soft time limit, cleaning up", self.request.id)
        raise
    except Exception as exc:
        logger.exception("Daily metric aggregation failed: %s", exc)
        raise self.retry(exc=exc) from exc


@celery_app.task(
    name="analytics.scheduled_report_generation",
    base=OrgScopedTask,
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    soft_time_limit=1800,
    time_limit=3600,
)
def scheduled_report_generation(self, report_id: str, org_id: str | None = None) -> dict[str, Any]:
    """Generate a queued report by its ID.

    Used for async report generation dispatched from the API. ``org_id`` is
    required (OrgScopedTask refuses a call without it); the report is loaded
    inside ``tenant_context(org_id)`` and filtered by it explicitly, so a
    report id from another org is "not found".
    """
    logger.info("Starting report generation for report_id=%s", report_id)

    async def _generate():
        from sqlalchemy import and_, select

        from app.modules.analytics.models import Report
        from app.modules.analytics.report_builder import generate_report

        async with async_session() as db:
            try:
                query = select(Report).where(
                    and_(
                        Report.id == UUID(report_id),
                        Report.org_id == UUID(str(org_id)),
                        Report.deleted_at.is_(None),
                    )
                )
                result = await db.execute(query)
                report = result.scalar_one_or_none()

                if not report:
                    return {"error": f"Report {report_id} not found"}

                report = await generate_report(db, report)
                await db.commit()

                return {
                    "report_id": str(report.id),
                    "status": report.status,
                    "file_path": report.file_path,
                    "file_size": report.file_size,
                }

            except (SQLAlchemyError, ValueError, TypeError, KeyError) as exc:
                logger.error("DB error during report generation for %s: %s", report_id, exc, exc_info=True)
                await db.rollback()
                raise

    try:
        result = _run_async(_generate())
        logger.info("Report generation complete: %s", result)
        return cast("dict[str, Any]", result)
    except SoftTimeLimitExceeded:
        logger.warning("Task %s hit soft time limit, cleaning up", self.request.id)
        raise
    except Exception as exc:
        logger.exception("Report generation failed for %s: %s", report_id, exc)
        raise self.retry(exc=exc) from exc


@celery_app.task(
    name="analytics.import_royalties",
    base=OrgScopedTask,
    bind=True,
    max_retries=0,
    soft_time_limit=1800,
    time_limit=3600,
)
def import_royalties_task(
    self,
    org_id: str,
    platform: str,
    csv_text: str,
    actor_user_id: str | None = None,
    file_name: str | None = None,
) -> dict[str, Any]:
    """Import one distributor royalty report in the background.

    The same code path as ``POST /api/v1/royalties/import`` (the unified
    importer in ``app.modules.analytics.royalty_importer``): parse, merge by
    natural key, upsert, audit, emit ``royalties.import.completed``. Not
    retried: a report that failed to parse fails the same way again, and a
    re-run after a fix is idempotent anyway.
    """

    async def _run() -> dict[str, Any]:
        from app.modules.analytics.royalty_importer import import_royalties

        async with async_session() as db:
            try:
                result = await import_royalties(
                    db,
                    UUID(org_id),
                    platform,
                    csv_text,
                    actor_user_id=actor_user_id,
                    file_name=file_name,
                    source="csv-task",
                )
                await db.commit()
            except Exception:
                await db.rollback()
                raise
            return cast("dict[str, Any]", result.model_dump(mode="json"))

    return cast("dict[str, Any]", _run_async(_run()))


# Amazon publishes no royalty-reporting API for KDP. An earlier version of
# this module signed requests to an invented ``kdp.amazon.com/api/reports/v1``
# endpoint; KDP royalties come in only through the KDP report CSV import.
KDP_API_UNAVAILABLE = (
    "Amazon KDP has no public royalty-reporting API. Download the royalty report "
    "from the KDP Reports page and import the CSV."
)


def _previous_month() -> tuple[datetime, datetime]:
    now = datetime.now(UTC)
    first_of_this_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    period_start = (first_of_this_month - timedelta(days=1)).replace(day=1)
    return period_start, first_of_this_month


async def _fetch_vendor_royalties(acct_platform: str) -> tuple[str, list[dict[str, Any]], str | None]:
    """Return ``(status, records, message)`` for one publishing account.

    ``status`` is ``fetched``, ``not_configured`` (no credentials),
    ``unavailable`` (the vendor has no API) or ``unsupported``.
    """
    period_start, period_end = _previous_month()
    first_day, last_day = period_start.date(), (period_end - timedelta(days=1)).date()
    if acct_platform == "kdp":
        return "unavailable", [], KDP_API_UNAVAILABLE
    if acct_platform == "ingramspark":
        from app.modules.analytics.ingram_client import get_ingram_client

        ingram = get_ingram_client()
        if ingram is None:
            return "not_configured", [], "IngramSpark API credentials are not configured; import the CSV report."
        return "fetched", await ingram.fetch_royalties(first_day, last_day), None
    if acct_platform == "d2d":
        from app.modules.analytics.d2d_client import get_d2d_client

        d2d = get_d2d_client()
        if d2d is None:
            return "not_configured", [], "Draft2Digital API credentials are not configured; import the CSV report."
        return "fetched", await d2d.fetch_royalties(first_day, last_day), None
    return "unsupported", [], f"No royalty source for platform {acct_platform!r}."


@celery_app.task(
    name="analytics.royalty_sync",
    base=OrgScopedTask,
    bind=True,
    max_retries=3,
    default_retry_delay=600,
    soft_time_limit=300,
    time_limit=600,
)
def royalty_sync(self, org_id: str, platform: str | None = None) -> dict[str, Any]:
    """Pull last month's royalties from the vendor APIs an org has connected.

    For each active publishing account: IngramSpark and Draft2Digital go
    through their clients (``ingram_client.py`` / ``d2d_client.py``, whose
    endpoints are unverified -- see those modules) and the unified upsert, so
    a re-sync never duplicates rows. KDP is reported as ``unavailable``.

    (This task used to feed ``PublishingAccount.credentials_encrypted`` to
    the CSV parser as if it were a pending report, with the account id as the
    org id. Credentials are not reports; that path is gone.)
    """
    logger.info("Starting royalty sync for org_id=%s, platform=%s", org_id, platform)

    async def _sync() -> dict[str, Any]:
        from sqlalchemy import and_, select

        from app.models.publishing import PublishingAccount, PublishingAccountStatus
        from app.modules.analytics.royalty_importer import import_normalised_records

        async with async_session() as db:
            conditions = [
                PublishingAccount.org_id == UUID(org_id),
                PublishingAccount.deleted_at.is_(None),
                PublishingAccount.status == PublishingAccountStatus.ACTIVE,
            ]
            if platform:
                conditions.append(PublishingAccount.platform == platform)
            accounts = (await db.execute(select(PublishingAccount).where(and_(*conditions)))).scalars().all()
            if not accounts:
                return {
                    "status": "completed",
                    "records_synced": 0,
                    "platforms_checked": 0,
                    "details": [],
                    "message": "No active publishing accounts found for this organization.",
                }

            total = 0
            details: list[dict[str, Any]] = []
            for account in accounts:
                acct_platform = account.platform.value if hasattr(account.platform, "value") else str(account.platform)
                detail: dict[str, Any] = {
                    "account_id": str(account.id),
                    "platform": acct_platform,
                    "records_synced": 0,
                    "errors": [],
                }
                try:
                    status, records, message = await _fetch_vendor_royalties(acct_platform)
                    detail["status"] = status
                    if message:
                        detail["message"] = message
                    if records:
                        analytics_platform = _PUBLISHING_TO_ANALYTICS_PLATFORM[acct_platform]
                        summary = await import_normalised_records(
                            db, UUID(org_id), analytics_platform, records, source="api"
                        )
                        synced = summary.records_created + summary.records_updated
                        detail["records_synced"] = synced
                        detail["records_unchanged"] = summary.records_unchanged
                        total += synced
                except (ConnectionError, TimeoutError, ValueError, KeyError, httpx.HTTPError) as exc:
                    logger.error(
                        "Royalty sync failed for account %s (platform=%s): %s",
                        account.id,
                        acct_platform,
                        exc,
                        exc_info=True,
                    )
                    detail["status"] = "error"
                    detail["errors"].append(str(exc)[:500])
                except Exception as exc:  # vendor client errors (IngramSparkError, D2DError)
                    logger.error("Royalty sync failed for account %s: %s", account.id, exc, exc_info=True)
                    detail["status"] = "error"
                    detail["errors"].append(str(exc)[:500])
                details.append(detail)

            await db.commit()

            if all(d["status"] == "error" for d in details):
                overall = "failed"
            elif any(d["status"] == "error" for d in details):
                overall = "partial"
            else:
                overall = "completed"
            return {
                "status": overall,
                "records_synced": total,
                "platforms_checked": len(details),
                "details": details,
            }

    try:
        result = _run_async(_sync())
        logger.info("Royalty sync complete for org %s: %s", org_id, result)
        return cast("dict[str, Any]", result)
    except SoftTimeLimitExceeded:
        logger.warning("Task %s hit soft time limit, cleaning up", self.request.id)
        raise
    except Exception as exc:
        logger.exception("Royalty sync failed for org %s: %s", org_id, exc)
        raise self.retry(exc=exc) from exc


# ---------- Celery Beat Schedule (for periodic tasks) ----------
# Registered centrally in app.tasks.scheduler.CELERY_BEAT_SCHEDULE (P-23: this
# module used to mutate celery_app.conf.beat_schedule at import time, so the
# schedule depended on import order). Kept as a dict for reference.

ANALYTICS_BEAT_SCHEDULE = {
    "daily-metric-aggregation": {
        "task": "analytics.daily_metric_aggregation",
        "schedule": 86400.0,  # Every 24 hours
    },
}
