"""Celery tasks for the Marketing & Launch Command module.

Handles:
- Scheduled email sends
- Social post reminders
- ARC follow-up emails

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

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from celery.exceptions import SoftTimeLimitExceeded

from app.tasks import celery_app
from app.tasks.base import OrgScopedTask
from app.tasks.reliability import ClaimState, TaskInProgressError, TaskStateStore

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Scheduled e-mail: one claim per recipient (Q-04)
# ---------------------------------------------------------------------------
# A sequence e-mail goes to every recipient in a loop. Its status used to be
# written only after the whole loop, so a crash (or a retry, or the sweep
# enqueueing the same sequence again) re-sent it to everyone already reached.
# Now each (sequence, e-mail, recipient) send takes a P-23 claim
# (``TaskStateStore``, ``SET NX EX``) before it goes out and marks it done
# after; a later run skips recipients whose claim is done. The recipient
# address is hashed into the key, so Redis holds no e-mail addresses.

RECIPIENT_CLAIM_TASK = "marketing.send_scheduled_emails.recipient"
# Covers one SendGrid call; if the worker dies holding it, the claim expires
# and the recipient is tried again (at-least-once only for that one send).
RECIPIENT_CLAIM_LEASE_SECONDS = 300


def recipient_claim_key(sequence_id: str, email_id: str, recipient: str) -> str:
    digest = hashlib.sha256(recipient.strip().lower().encode("utf-8")).hexdigest()[:32]
    return f"{sequence_id}:{email_id}:{digest}"


def _recipient_store() -> TaskStateStore:
    return TaskStateStore()


@dataclass
class _TemplateOutcome:
    sent: int = 0  # sent in this run
    already_sent: int = 0  # claim was done: an earlier run reached them
    failed: int = 0
    in_flight: int = 0  # another worker holds the claim right now


def send_template_to_recipients(
    *,
    sequence_id: str,
    email_id: str,
    recipients: list[str],
    send: Any,
    store: TaskStateStore | None = None,
) -> _TemplateOutcome:
    """Send one template to every recipient not already reached."""
    store = store or _recipient_store()
    outcome = _TemplateOutcome()
    for recipient in recipients:
        key = recipient_claim_key(sequence_id, email_id, recipient)
        claim = store.claim(RECIPIENT_CLAIM_TASK, key, RECIPIENT_CLAIM_LEASE_SECONDS)
        if claim.state is ClaimState.DONE:
            outcome.already_sent += 1
            continue
        if claim.state is ClaimState.RUNNING:
            outcome.in_flight += 1
            continue
        try:
            ok = bool(send(recipient))
        except BaseException:
            store.release(claim)  # not sent: a retry may try this recipient again
            raise
        if ok:
            store.complete(claim)
            outcome.sent += 1
        else:
            store.release(claim)
            outcome.failed += 1
            logger.warning("Scheduled e-mail %s of sequence %s: one recipient failed", email_id, sequence_id)
    return outcome


@celery_app.task(
    name="marketing.send_scheduled_emails",
    base=OrgScopedTask,
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    soft_time_limit=300,
    time_limit=600,
)
def send_scheduled_emails(self, sequence_id: str, org_id: str) -> dict:
    """Send scheduled emails for an active email sequence.

    Checks all email templates in the sequence and sends any that are due
    based on their delay_days / delay_hours configuration. Each recipient is
    claimed before the send (see above), so a redelivery or retry never
    reaches the same recipient twice. A template ends ``SENT`` only when every
    recipient was reached; ``FAILED`` when any recipient failed (there is no
    partial status; the per-recipient claims remember who was reached). While
    another worker holds a recipient's claim the template stays ``SCHEDULED``
    and the task retries later.
    """
    import asyncio

    from app.database import async_session
    from app.models.marketing import EmailSendStatus
    from app.modules.marketing.service import MarketingService
    from app.modules.notifications.email import send_transactional_email

    async def _process():
        async with async_session() as db:
            service = MarketingService(db)
            sequence = await service.get_email_sequence(UUID(sequence_id), UUID(org_id))
            if not sequence:
                logger.warning(f"Sequence {sequence_id} not found")
                return {"status": "not_found"}

            recipients = list((sequence.settings or {}).get("recipient_emails", []))

            sent_count = 0
            failed_count = 0
            recipients_sent = 0
            recipients_skipped = 0
            in_flight = False
            for template in sequence.emails:
                if template.send_status != EmailSendStatus.SCHEDULED:
                    continue
                if not (template.scheduled_at and template.scheduled_at <= datetime.now(UTC)):
                    continue

                def _send(recipient_email: str, template=template) -> bool:
                    return send_transactional_email(
                        to_email=recipient_email,
                        template_name=template.template_type.value,
                        context=template.personalization_fields or {},
                        subject_override=template.subject,
                    )

                outcome = send_template_to_recipients(
                    sequence_id=sequence_id,
                    email_id=str(template.id),
                    recipients=recipients,
                    send=_send,
                )
                recipients_sent += outcome.sent
                recipients_skipped += outcome.already_sent

                if outcome.in_flight:
                    in_flight = True  # leave SCHEDULED; decided on the retry
                elif outcome.failed:
                    template.send_status = EmailSendStatus.FAILED
                    failed_count += 1
                    logger.error(
                        f"Email '{template.subject}' failed for {outcome.failed} of {len(recipients)} "
                        f"recipient(s) in sequence {sequence_id}"
                    )
                else:
                    template.send_status = EmailSendStatus.SENT
                    template.sent_at = datetime.now(UTC)
                    sent_count += 1
                    logger.info(f"Sent email '{template.subject}' for sequence {sequence_id}")

            sequence.sent_count += sent_count
            await db.commit()

            if in_flight:
                raise TaskInProgressError(f"sequence {sequence_id}: a recipient send is in flight elsewhere")

            return {
                "status": "ok",
                "sent_count": sent_count,
                "failed_count": failed_count,
                "recipients_sent": recipients_sent,
                "recipients_skipped": recipients_skipped,
            }

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(_process())
    except SoftTimeLimitExceeded:
        logger.warning("Task %s hit soft time limit, cleaning up", self.request.id)
        raise
    except Exception as exc:
        logger.error(f"Failed to send scheduled emails: {exc}", exc_info=True)
        raise self.retry(exc=exc) from exc
    finally:
        loop.close()


@celery_app.task(
    name="marketing.send_social_post_reminders",
    base=OrgScopedTask,
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    soft_time_limit=60,
    time_limit=120,
)
def send_social_post_reminders(self, org_id: str) -> dict:
    """Send reminders for social posts that are scheduled within the next 24 hours.

    This task is meant to be run periodically (e.g., every 6 hours) by a
    Celery Beat schedule.
    """
    import asyncio

    from sqlalchemy import and_, select

    from app.database import async_session
    from app.models.marketing import SocialPost, SocialPostStatus
    from app.modules.notifications.models import NotificationType
    from app.modules.notifications.schemas import CreateNotification
    from app.modules.notifications.service import create_notification

    async def _process():
        async with async_session() as db:
            now = datetime.now(UTC)
            tomorrow = now + timedelta(hours=24)

            stmt = select(SocialPost).where(
                and_(
                    SocialPost.org_id == UUID(org_id),
                    SocialPost.status == SocialPostStatus.SCHEDULED,
                    SocialPost.scheduled_at >= now,
                    SocialPost.scheduled_at <= tomorrow,
                    SocialPost.deleted_at.is_(None),
                )
            )
            result = await db.execute(stmt)
            posts = list(result.scalars().all())

            reminders_sent = 0
            for post in posts:
                await create_notification(
                    db,
                    CreateNotification(
                        user_id=post.created_by,
                        org_id=post.org_id,
                        type=NotificationType.INFO,
                        title="Social Post Reminder",
                        message=(
                            f"Your {post.platform.value} post is scheduled "
                            f"for {post.scheduled_at:%Y-%m-%d %H:%M} UTC."
                        ),
                        data={"post_id": str(post.id), "platform": post.platform.value},
                    ),
                )
                logger.info(f"Reminder: Social post for {post.platform.value} " f"scheduled at {post.scheduled_at}")
                reminders_sent += 1

            await db.commit()
            return {"status": "ok", "reminders_sent": reminders_sent}

    try:
        loop = asyncio.new_event_loop()
        return loop.run_until_complete(_process())
    except SoftTimeLimitExceeded:
        logger.warning("Task %s hit soft time limit, cleaning up", self.request.id)
        raise
    except Exception as exc:
        logger.error(f"Failed to send social post reminders: {exc}", exc_info=True)
        raise self.retry(exc=exc) from exc
    finally:
        loop.close()


@celery_app.task(
    name="marketing.send_arc_follow_ups",
    base=OrgScopedTask,
    bind=True,
    max_retries=3,
    default_retry_delay=120,
    soft_time_limit=300,
    time_limit=600,
)
def send_arc_follow_ups(self, org_id: str, days_since_send: int = 7) -> dict:
    """Send follow-up emails to ARC recipients who have not submitted reviews.

    Targets recipients whose copies were sent more than `days_since_send`
    days ago and who have not yet submitted a review.
    """
    import asyncio

    from app.database import async_session
    from app.modules.marketing.arc_manager import ARCManager
    from app.modules.notifications.email import send_transactional_email

    async def _process():
        async with async_session() as db:
            manager = ARCManager(db)
            pending = await manager.get_pending_follow_ups(
                org_id=UUID(org_id),
                days_since_send=days_since_send,
            )

            follow_ups_sent = 0
            for recipient_info in pending:
                ok = send_transactional_email(
                    to_email=recipient_info["email"],
                    template_name="welcome",
                    context={"name": recipient_info.get("name", "Reader")},
                    subject_override=(
                        f"Friendly reminder: We'd love your review " f"({recipient_info['days_since_send']} days ago)"
                    ),
                )
                if ok:
                    follow_ups_sent += 1
                    logger.info(
                        f"ARC follow-up sent to {recipient_info['email']} "
                        f"({recipient_info['days_since_send']} days since send)"
                    )
                else:
                    logger.warning(
                        f"ARC follow-up failed for {recipient_info['email']} "
                        f"({recipient_info['days_since_send']} days since send)"
                    )

            return {"status": "ok", "follow_ups_sent": follow_ups_sent}

    try:
        loop = asyncio.new_event_loop()
        return loop.run_until_complete(_process())
    except SoftTimeLimitExceeded:
        logger.warning("Task %s hit soft time limit, cleaning up", self.request.id)
        raise
    except Exception as exc:
        logger.error(f"Failed to send ARC follow-ups: {exc}", exc_info=True)
        raise self.retry(exc=exc) from exc
    finally:
        loop.close()


@celery_app.task(name="marketing.generate_launch_plan_async", base=OrgScopedTask, soft_time_limit=1800, time_limit=3600)
def generate_launch_plan_async(
    org_id: str,
    user_id: str,
    request_data: dict,
) -> dict:
    """Asynchronously generate a launch plan using AI.

    Used for LLM-based generation which may take longer.
    The result is saved to the database and a notification is sent.
    """
    import asyncio

    from app.database import async_session
    from app.modules.marketing.launch_planner import LaunchPlanner
    from app.modules.marketing.schemas import GenerateLaunchPlanRequest
    from app.modules.marketing.service import MarketingService

    async def _process():
        request = GenerateLaunchPlanRequest(**request_data)
        planner = LaunchPlanner()
        plan_data = await planner.generate_plan_with_ai(request)

        async with async_session() as db:
            service = MarketingService(db)
            plan = await service.save_generated_plan(
                org_id=UUID(org_id),
                user_id=UUID(user_id),
                plan_data=plan_data,
                ai_metadata={
                    "generator": "ai",
                    "request": request_data,
                },
            )
            await db.commit()
            return {"status": "ok", "plan_id": str(plan.id)}

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(_process())
    except Exception as exc:
        logger.error(f"Failed to generate launch plan: {exc}", exc_info=True)
        return {"status": "error", "error": str(exc)}
    finally:
        loop.close()
