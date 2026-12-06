"""Outbound webhooks: endpoint management, outbox fan-out and signed delivery.

Request path (never sends anything)::

    producer --emit_event--> platform_events (same transaction as the change)

Worker path (Celery task ``webhooks.deliver``, see ``app/tasks/webhooks.py``)::

    sweep:   fan_out()          platform_events (undispatched)
                                  -> webhook_deliveries, one per matching
                                     active endpoint of the SAME org;
                                     event marked dispatched
             due_delivery_ids() -> one task per due delivery
    deliver: attempt_delivery() claim -> sign -> safe_post -> log attempt ->
                                succeeded | retry with backoff | failed

Guarantees:

* **Never inline.** Nothing in a request handler performs HTTP; the "send
  test event" action only writes a delivery row and enqueues the task.
* **At most once per endpoint per event.** ``(endpoint_id, event_id)`` is
  unique, so an event fans out to an endpoint once however many sweeps see
  it; each attempt is claimed with a conditional UPDATE on
  ``attempt_count`` so two workers cannot send the same attempt.
* **Retry with exponential backoff** -- ``backoff_seconds(n)`` after the
  n-th failed attempt (60 s doubling, capped at 1 h) -- until
  ``settings.WEBHOOK_MAX_ATTEMPTS`` attempts (8 by default, about 2 h) have
  failed; the delivery is then ``failed``. Retry state lives in the database,
  so a worker restart loses nothing.
* **Auto-disable** after ``DISABLE_AFTER_CONSECUTIVE_FAILURES`` (20)
  consecutive failed attempts across all of an endpoint's deliveries; any 2xx
  resets the counter. Test events never count.
* **SSRF.** URLs are validated at registration and every attempt goes through
  ``app.core.safe_fetch.safe_post`` (address pinning, re-validated on each
  attempt, redirects not followed).
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.audit import record_audit
from app.core.exceptions import NotFoundError, ValidationError
from app.core.safe_fetch import ResponseTooLargeError, UnsafeURLError, safe_post, validate_url
from app.models.platform import PlatformEvent
from app.modules.webhooks import signing
from app.modules.webhooks.catalogue import TEST_EVENT_TYPE, matches
from app.modules.webhooks.models import (
    DELIVERY_CANCELLED,
    DELIVERY_FAILED,
    DELIVERY_PENDING,
    DELIVERY_STATES,
    DELIVERY_SUCCEEDED,
    WebhookDelivery,
    WebhookDeliveryAttempt,
    WebhookEndpoint,
)
from app.modules.webhooks.schemas import EndpointCreate, EndpointUpdate

logger = logging.getLogger(__name__)

# An endpoint is disabled after this many consecutive failed attempts.
DISABLE_AFTER_CONSECUTIVE_FAILURES = 20
BACKOFF_BASE_SECONDS = 60
BACKOFF_MAX_SECONDS = 3600
# Stored per attempt; the full response is never kept.
RESPONSE_BODY_LIMIT = 2048
ERROR_LIMIT = 500
# Bodies above this are cut off by safe_fetch (the attempt is then a failure).
MAX_RESPONSE_BYTES = 256 * 1024
MAX_ENDPOINTS_PER_ORG = 20
FAN_OUT_BATCH = 200
DUE_BATCH = 500
USER_AGENT = "SelfPublisherForge-Webhooks/1.0"

HEADER_EVENT_ID = "X-SPF-Event-Id"
HEADER_EVENT_TYPE = "X-SPF-Event-Type"
HEADER_DELIVERY_ID = "X-SPF-Delivery-Id"
HEADER_ATTEMPT = "X-SPF-Delivery-Attempt"
HEADER_TIMESTAMP = "X-SPF-Timestamp"
HEADER_SIGNATURE = "X-SPF-Signature"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; treat them as UTC."""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _clip(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    return text if len(text) <= limit else text[: limit - 1] + "…"


def backoff_seconds(failed_attempts: int) -> int:
    """Delay before the next attempt after ``failed_attempts`` failures (>= 1)."""
    exponent = max(failed_attempts - 1, 0)
    return int(min(BACKOFF_BASE_SECONDS * (2**exponent), BACKOFF_MAX_SECONDS))


def endpoint_status(endpoint: WebhookEndpoint) -> str:
    if endpoint.disabled_at is not None:
        return "disabled"
    return "active" if endpoint.is_active else "inactive"


def endpoint_to_dict(endpoint: WebhookEndpoint) -> dict[str, Any]:
    return {
        "id": endpoint.id,
        "url": endpoint.url,
        "description": endpoint.description,
        "event_types": list(endpoint.event_types or []),
        "is_active": endpoint.is_active,
        "status": endpoint_status(endpoint),
        "consecutive_failures": endpoint.consecutive_failures or 0,
        "disabled_at": endpoint.disabled_at,
        "disabled_reason": endpoint.disabled_reason,
        "last_delivery_at": endpoint.last_delivery_at,
        "last_response_code": endpoint.last_response_code,
        "secret_rotated_at": endpoint.secret_rotated_at,
        "previous_secret_expires_at": endpoint.previous_secret_expires_at,
        "created_at": endpoint.created_at,
        "updated_at": endpoint.updated_at,
    }


async def validate_target_url(url: str) -> str:
    """Refuse URLs safe_fetch would refuse (private/loopback/metadata, bad scheme/port)."""
    url = url.strip()
    try:
        await validate_url(url)
    except UnsafeURLError as exc:
        raise ValidationError(f"Webhook URL refused: {exc}") from exc
    return url


def _envelope(event_id: uuid.UUID, event_type: str, org_id: uuid.UUID, created_at: datetime | None, data: Any) -> dict:
    return {
        "id": str(event_id),
        "type": event_type,
        "created_at": (_aware(created_at) or _now()).isoformat(),
        "org_id": str(org_id),
        "data": data if data is not None else {},
    }


def encode_body(envelope: dict[str, Any]) -> bytes:
    """The exact bytes that are signed and sent."""
    return json.dumps(envelope, separators=(",", ":"), sort_keys=True, default=str).encode("utf-8")


# ---------------------------------------------------------------------------
# Endpoint management (request path; no network except DNS validation)
# ---------------------------------------------------------------------------


async def list_endpoints(db: AsyncSession, org_id: uuid.UUID) -> list[WebhookEndpoint]:
    result = await db.execute(
        select(WebhookEndpoint)
        .where(WebhookEndpoint.org_id == org_id, WebhookEndpoint.deleted_at.is_(None))
        .order_by(WebhookEndpoint.created_at, WebhookEndpoint.id)
    )
    return list(result.scalars().all())


async def get_endpoint(db: AsyncSession, org_id: uuid.UUID, endpoint_id: uuid.UUID) -> WebhookEndpoint:
    result = await db.execute(
        select(WebhookEndpoint).where(
            WebhookEndpoint.id == endpoint_id,
            WebhookEndpoint.org_id == org_id,
            WebhookEndpoint.deleted_at.is_(None),
        )
    )
    endpoint = result.scalar_one_or_none()
    if endpoint is None:
        raise NotFoundError("Webhook endpoint")
    return endpoint


async def create_endpoint(
    db: AsyncSession, org_id: uuid.UUID, actor_user_id: uuid.UUID | None, data: EndpointCreate
) -> tuple[WebhookEndpoint, str]:
    """Register an endpoint. Returns it and its secret (shown to the user once)."""
    url = await validate_target_url(data.url)
    count = await db.scalar(
        select(func.count())
        .select_from(WebhookEndpoint)
        .where(WebhookEndpoint.org_id == org_id, WebhookEndpoint.deleted_at.is_(None))
    )
    if (count or 0) >= MAX_ENDPOINTS_PER_ORG:
        raise ValidationError(f"An organization can register at most {MAX_ENDPOINTS_PER_ORG} webhook endpoints.")

    secret = signing.generate_secret()
    endpoint = WebhookEndpoint(
        id=uuid.uuid4(),
        org_id=org_id,
        url=url,
        description=data.description,
        event_types=list(data.event_types),
        is_active=data.is_active,
        secret_encrypted=signing.encrypt_secret(secret),
        consecutive_failures=0,
        created_by=actor_user_id,
    )
    db.add(endpoint)
    await db.flush()
    await record_audit(
        db,
        actor_user_id=actor_user_id,
        org_id=org_id,
        action="webhook.created",
        target_type="webhook_endpoint",
        target_id=endpoint.id,
        metadata={"url": url, "event_types": endpoint.event_types},
    )
    await db.refresh(endpoint)
    return endpoint, secret


async def update_endpoint(
    db: AsyncSession,
    org_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    endpoint_id: uuid.UUID,
    data: EndpointUpdate,
) -> WebhookEndpoint:
    endpoint = await get_endpoint(db, org_id, endpoint_id)
    fields = data.model_dump(exclude_unset=True)
    changed: list[str] = []
    if fields.get("url") is not None:
        endpoint.url = await validate_target_url(fields["url"])
        changed.append("url")
    if fields.get("event_types") is not None:
        endpoint.event_types = list(fields["event_types"])
        changed.append("event_types")
    if "description" in fields:
        endpoint.description = fields["description"]
        changed.append("description")
    if fields.get("is_active") is not None:
        endpoint.is_active = bool(fields["is_active"])
        if endpoint.is_active:
            # Re-enabling (also after an automatic disable) starts afresh.
            endpoint.disabled_at = None
            endpoint.disabled_reason = None
            endpoint.consecutive_failures = 0
        changed.append("is_active")
    await db.flush()
    await record_audit(
        db,
        actor_user_id=actor_user_id,
        org_id=org_id,
        action="webhook.updated",
        target_type="webhook_endpoint",
        target_id=endpoint.id,
        metadata={"changed": changed},
    )
    await db.refresh(endpoint)
    return endpoint


async def delete_endpoint(
    db: AsyncSession, org_id: uuid.UUID, actor_user_id: uuid.UUID | None, endpoint_id: uuid.UUID
) -> None:
    """Delete an endpoint and its delivery log (pending deliveries are dropped)."""
    endpoint = await get_endpoint(db, org_id, endpoint_id)
    delivery_ids = select(WebhookDelivery.id).where(
        WebhookDelivery.org_id == org_id, WebhookDelivery.endpoint_id == endpoint.id
    )
    await db.execute(
        delete(WebhookDeliveryAttempt).where(
            WebhookDeliveryAttempt.org_id == org_id, WebhookDeliveryAttempt.delivery_id.in_(delivery_ids)
        )
    )
    await db.execute(
        delete(WebhookDelivery).where(WebhookDelivery.org_id == org_id, WebhookDelivery.endpoint_id == endpoint.id)
    )
    await record_audit(
        db,
        actor_user_id=actor_user_id,
        org_id=org_id,
        action="webhook.deleted",
        target_type="webhook_endpoint",
        target_id=endpoint.id,
        metadata={"url": endpoint.url},
    )
    await db.delete(endpoint)
    await db.flush()


async def rotate_secret(
    db: AsyncSession,
    org_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    endpoint_id: uuid.UUID,
    overlap_hours: int = 24,
) -> tuple[WebhookEndpoint, str]:
    """New secret now; the old one keeps signing (alongside) for ``overlap_hours``."""
    endpoint = await get_endpoint(db, org_id, endpoint_id)
    now = _now()
    new_secret = signing.generate_secret()
    if overlap_hours > 0:
        endpoint.previous_secret_encrypted = endpoint.secret_encrypted
        endpoint.previous_secret_expires_at = now + timedelta(hours=overlap_hours)
    else:
        endpoint.previous_secret_encrypted = None
        endpoint.previous_secret_expires_at = None
    endpoint.secret_encrypted = signing.encrypt_secret(new_secret)
    endpoint.secret_rotated_at = now
    await db.flush()
    await record_audit(
        db,
        actor_user_id=actor_user_id,
        org_id=org_id,
        action="webhook.secret_rotated",
        target_type="webhook_endpoint",
        target_id=endpoint.id,
        metadata={"overlap_hours": overlap_hours},
    )
    await db.refresh(endpoint)
    return endpoint, new_secret


def signing_secrets(endpoint: WebhookEndpoint, now: datetime | None = None) -> list[str]:
    """Secrets that sign a delivery right now: current first, then the previous
    one while its overlap window lasts."""
    now = now or _now()
    out = [signing.decrypt_secret(endpoint.secret_encrypted)]
    expires = _aware(endpoint.previous_secret_expires_at)
    if endpoint.previous_secret_encrypted and expires is not None and expires > now:
        out.append(signing.decrypt_secret(endpoint.previous_secret_encrypted))
    return out


async def send_test_event(
    db: AsyncSession, org_id: uuid.UUID, actor_user_id: uuid.UUID | None, endpoint_id: uuid.UUID
) -> WebhookDelivery:
    """Queue a single-attempt ``webhook.test`` delivery. Sends nothing itself:
    the caller commits and enqueues ``webhooks.deliver`` with the delivery id."""
    endpoint = await get_endpoint(db, org_id, endpoint_id)
    event_id = uuid.uuid4()
    now = _now()
    delivery = WebhookDelivery(
        id=uuid.uuid4(),
        org_id=org_id,
        endpoint_id=endpoint.id,
        event_id=event_id,
        event_type=TEST_EVENT_TYPE,
        payload=_envelope(
            event_id,
            TEST_EVENT_TYPE,
            org_id,
            now,
            {"message": "Test event from SelfPublisherForge", "endpoint_id": str(endpoint.id)},
        ),
        is_test=True,
        status=DELIVERY_PENDING,
        attempt_count=0,
        max_attempts=1,
        next_attempt_at=now,
    )
    db.add(delivery)
    await db.flush()
    await db.refresh(delivery)
    return delivery


# ---------------------------------------------------------------------------
# Delivery log (request path)
# ---------------------------------------------------------------------------


async def list_deliveries(
    db: AsyncSession,
    org_id: uuid.UUID,
    endpoint_id: uuid.UUID,
    *,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[WebhookDelivery], int]:
    await get_endpoint(db, org_id, endpoint_id)  # 404 for another org's endpoint
    if status is not None and status not in DELIVERY_STATES:
        raise ValidationError(f"status must be one of {', '.join(DELIVERY_STATES)}")
    conditions = [WebhookDelivery.org_id == org_id, WebhookDelivery.endpoint_id == endpoint_id]
    if status is not None:
        conditions.append(WebhookDelivery.status == status)
    total = await db.scalar(select(func.count()).select_from(WebhookDelivery).where(*conditions))
    result = await db.execute(
        select(WebhookDelivery)
        .where(*conditions)
        .order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id)
        .limit(limit)
        .offset(offset)
    )
    return list(result.scalars().all()), int(total or 0)


async def get_delivery(
    db: AsyncSession, org_id: uuid.UUID, delivery_id: uuid.UUID
) -> tuple[WebhookDelivery, list[WebhookDeliveryAttempt]]:
    result = await db.execute(
        select(WebhookDelivery).where(WebhookDelivery.id == delivery_id, WebhookDelivery.org_id == org_id)
    )
    delivery = result.scalar_one_or_none()
    if delivery is None:
        raise NotFoundError("Webhook delivery")
    attempts = await db.execute(
        select(WebhookDeliveryAttempt)
        .where(WebhookDeliveryAttempt.org_id == org_id, WebhookDeliveryAttempt.delivery_id == delivery.id)
        .order_by(WebhookDeliveryAttempt.attempt_number)
    )
    return delivery, list(attempts.scalars().all())


# ---------------------------------------------------------------------------
# Worker path: fan-out and delivery. Callers run inside tenant_bypass (Celery
# tasks do automatically) and filter by org explicitly.
# ---------------------------------------------------------------------------


async def fan_out(db: AsyncSession, *, limit: int = FAN_OUT_BATCH) -> int:
    """Turn undispatched outbox events into deliveries for their org's matching
    active endpoints. Marks each event dispatched. Returns deliveries created.
    The caller commits."""
    max_attempts = max(int(get_settings().WEBHOOK_MAX_ATTEMPTS), 1)
    events = (
        (
            await db.execute(
                select(PlatformEvent)
                .where(PlatformEvent.dispatched_at.is_(None))
                .order_by(PlatformEvent.created_at, PlatformEvent.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        )
        .scalars()
        .all()
    )
    if not events:
        return 0

    endpoints_by_org: dict[uuid.UUID, list[WebhookEndpoint]] = {}
    created = 0
    now = _now()
    for event in events:
        org_endpoints = endpoints_by_org.get(event.org_id)
        if org_endpoints is None:
            org_endpoints = list(
                (
                    await db.execute(
                        select(WebhookEndpoint).where(
                            WebhookEndpoint.org_id == event.org_id,
                            WebhookEndpoint.is_active.is_(True),
                            WebhookEndpoint.disabled_at.is_(None),
                            WebhookEndpoint.deleted_at.is_(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            endpoints_by_org[event.org_id] = org_endpoints

        targets = [ep for ep in org_endpoints if matches(ep.event_types, event.event_type)]
        if targets:
            existing = set(
                (
                    await db.execute(
                        select(WebhookDelivery.endpoint_id).where(
                            WebhookDelivery.org_id == event.org_id, WebhookDelivery.event_id == event.id
                        )
                    )
                )
                .scalars()
                .all()
            )
            envelope = _envelope(event.id, event.event_type, event.org_id, event.created_at, event.payload)
            for ep in targets:
                if ep.id in existing:
                    continue
                db.add(
                    WebhookDelivery(
                        id=uuid.uuid4(),
                        org_id=event.org_id,
                        endpoint_id=ep.id,
                        event_id=event.id,
                        event_type=event.event_type,
                        payload=envelope,
                        is_test=False,
                        status=DELIVERY_PENDING,
                        attempt_count=0,
                        max_attempts=max_attempts,
                        next_attempt_at=now,
                    )
                )
                created += 1
        event.dispatched_at = now
    await db.flush()
    return created


async def due_delivery_ids(db: AsyncSession, *, limit: int = DUE_BATCH) -> list[uuid.UUID]:
    """Pending deliveries whose next attempt is due (including expired claims)."""
    result = await db.execute(
        select(WebhookDelivery.id)
        .where(
            WebhookDelivery.status == DELIVERY_PENDING,
            or_(WebhookDelivery.next_attempt_at.is_(None), WebhookDelivery.next_attempt_at <= _now()),
        )
        .order_by(WebhookDelivery.next_attempt_at)
        .limit(limit)
    )
    return list(result.scalars().all())


@dataclass(frozen=True)
class AttemptOutcome:
    attempted: bool
    status: str
    success: bool = False
    status_code: int | None = None
    retry_in: int | None = None  # seconds until the next attempt, when one is scheduled
    reason: str | None = None


async def _claim(db: AsyncSession, delivery: WebhookDelivery, now: datetime) -> bool:
    """Take the next attempt atomically. Exactly one caller wins per attempt."""
    lease = timedelta(seconds=float(get_settings().WEBHOOK_TIMEOUT_SECONDS) + 60)
    result = await db.execute(
        update(WebhookDelivery)
        .where(
            WebhookDelivery.id == delivery.id,
            WebhookDelivery.org_id == delivery.org_id,
            WebhookDelivery.status == DELIVERY_PENDING,
            WebhookDelivery.attempt_count == delivery.attempt_count,
            or_(WebhookDelivery.next_attempt_at.is_(None), WebhookDelivery.next_attempt_at <= now),
        )
        .values(attempt_count=WebhookDelivery.attempt_count + 1, next_attempt_at=now + lease)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    claimed = bool(getattr(result, "rowcount", 0))
    await db.refresh(delivery)
    return claimed


async def _cancel_pending_for_endpoint(db: AsyncSession, endpoint: WebhookEndpoint, reason: str) -> None:
    await db.execute(
        update(WebhookDelivery)
        .where(
            WebhookDelivery.org_id == endpoint.org_id,
            WebhookDelivery.endpoint_id == endpoint.id,
            WebhookDelivery.status == DELIVERY_PENDING,
            WebhookDelivery.is_test.is_(False),
        )
        .values(status=DELIVERY_CANCELLED, last_error=reason, completed_at=_now(), next_attempt_at=None)
        .execution_options(synchronize_session=False)
    )


async def attempt_delivery(db: AsyncSession, delivery_id: uuid.UUID) -> AttemptOutcome:
    """Make the next attempt of one delivery, log it, and schedule what follows.

    Commits. Returns ``attempted=False`` when there is nothing to do (already
    finished, not yet due, or another worker claimed this attempt).
    """
    delivery = (await db.execute(select(WebhookDelivery).where(WebhookDelivery.id == delivery_id))).scalar_one_or_none()
    if delivery is None:
        return AttemptOutcome(attempted=False, status="missing", reason="no such delivery")
    if delivery.status != DELIVERY_PENDING:
        return AttemptOutcome(attempted=False, status=delivery.status, reason="already finished")

    now = _now()
    if not await _claim(db, delivery, now):
        return AttemptOutcome(attempted=False, status=delivery.status, reason="not due or claimed elsewhere")
    attempt_number = delivery.attempt_count

    endpoint = (
        await db.execute(
            select(WebhookEndpoint).where(
                WebhookEndpoint.id == delivery.endpoint_id,
                WebhookEndpoint.org_id == delivery.org_id,
                WebhookEndpoint.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if endpoint is None or (not delivery.is_test and (not endpoint.is_active or endpoint.disabled_at is not None)):
        delivery.status = DELIVERY_CANCELLED
        delivery.last_error = "endpoint deleted or disabled before delivery"
        delivery.completed_at = now
        delivery.next_attempt_at = None
        await db.commit()
        return AttemptOutcome(attempted=False, status=DELIVERY_CANCELLED, reason=delivery.last_error)

    body = encode_body(delivery.payload)
    status_code: int | None = None
    response_text: str | None = None
    error: str | None = None
    started = time.monotonic()
    try:
        secrets_ = signing_secrets(endpoint, now)
        timestamp = int(time.time())
        headers = {
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            HEADER_EVENT_ID: str(delivery.event_id),
            HEADER_EVENT_TYPE: delivery.event_type,
            HEADER_DELIVERY_ID: str(delivery.id),
            HEADER_ATTEMPT: str(attempt_number),
            HEADER_TIMESTAMP: str(timestamp),
            HEADER_SIGNATURE: signing.signature_header(secrets_, timestamp, body),
        }
        response = await safe_post(
            endpoint.url,
            content=body,
            headers=headers,
            timeout=float(get_settings().WEBHOOK_TIMEOUT_SECONDS),
            max_bytes=MAX_RESPONSE_BYTES,
            max_redirects=0,
        )
        status_code = response.status_code
        response_text = response.text
        if not 200 <= status_code < 300:
            error = f"HTTP {status_code}"
    except UnsafeURLError as exc:
        # max_redirects=0: safe_fetch reports a 3xx with a Location this way.
        if str(exc).startswith("too many redirects"):
            error = "redirect not followed (3xx responses count as failures)"
        else:
            error = f"refused by SSRF guard: {exc}"
    except ResponseTooLargeError as exc:
        error = f"response too large: {exc}"
    except httpx.TimeoutException:
        error = f"timed out after {get_settings().WEBHOOK_TIMEOUT_SECONDS}s"
    except (httpx.HTTPError, OSError) as exc:
        error = f"connection error: {type(exc).__name__}: {exc}"
    except signing.SecretDecryptionError as exc:
        error = str(exc)
    latency_ms = int((time.monotonic() - started) * 1000)
    success = error is None
    finished = _now()

    db.add(
        WebhookDeliveryAttempt(
            id=uuid.uuid4(),
            org_id=delivery.org_id,
            delivery_id=delivery.id,
            attempt_number=attempt_number,
            success=success,
            status_code=status_code,
            latency_ms=latency_ms,
            response_body=_clip(response_text, RESPONSE_BODY_LIMIT),
            error=_clip(error, ERROR_LIMIT),
            request_url=endpoint.url,
        )
    )

    delivery.last_status_code = status_code
    delivery.last_error = _clip(error, ERROR_LIMIT)
    retry_in: int | None = None
    if success:
        delivery.status = DELIVERY_SUCCEEDED
        delivery.completed_at = finished
        delivery.next_attempt_at = None
    elif attempt_number >= delivery.max_attempts:
        delivery.status = DELIVERY_FAILED
        delivery.completed_at = finished
        delivery.next_attempt_at = None
        logger.warning(
            "webhook delivery gave up | delivery=%s endpoint=%s attempts=%s error=%s",
            delivery.id,
            endpoint.id,
            attempt_number,
            error,
        )
    else:
        retry_in = backoff_seconds(attempt_number)
        delivery.next_attempt_at = finished + timedelta(seconds=retry_in)

    endpoint.last_delivery_at = finished
    endpoint.last_response_code = status_code
    if not delivery.is_test:
        if success:
            endpoint.consecutive_failures = 0
        else:
            endpoint.consecutive_failures = (endpoint.consecutive_failures or 0) + 1
            if endpoint.consecutive_failures >= DISABLE_AFTER_CONSECUTIVE_FAILURES and endpoint.disabled_at is None:
                reason = f"disabled after {endpoint.consecutive_failures} consecutive failed deliveries"
                endpoint.is_active = False
                endpoint.disabled_at = finished
                endpoint.disabled_reason = reason
                await db.flush()
                await _cancel_pending_for_endpoint(db, endpoint, reason)
                await record_audit(
                    db,
                    actor_user_id=None,
                    org_id=endpoint.org_id,
                    action="webhook.disabled",
                    target_type="webhook_endpoint",
                    target_id=endpoint.id,
                    metadata={"consecutive_failures": endpoint.consecutive_failures, "last_error": _clip(error, 200)},
                )
                retry_in = None
                if delivery.status == DELIVERY_PENDING:
                    delivery.status = DELIVERY_CANCELLED
                    delivery.completed_at = finished
                    delivery.next_attempt_at = None
                logger.warning("webhook endpoint disabled | endpoint=%s reason=%s", endpoint.id, reason)

    await db.commit()
    return AttemptOutcome(
        attempted=True,
        status=delivery.status,
        success=success,
        status_code=status_code,
        retry_in=retry_in,
        reason=error,
    )


async def sweep(db: AsyncSession) -> tuple[int, list[uuid.UUID]]:
    """Fan out the outbox, commit, and return (deliveries created, due ids)."""
    created = await fan_out(db)
    await db.commit()
    return created, await due_delivery_ids(db)


__all__ = [
    "BACKOFF_BASE_SECONDS",
    "BACKOFF_MAX_SECONDS",
    "DISABLE_AFTER_CONSECUTIVE_FAILURES",
    "AttemptOutcome",
    "attempt_delivery",
    "backoff_seconds",
    "create_endpoint",
    "delete_endpoint",
    "due_delivery_ids",
    "encode_body",
    "endpoint_status",
    "endpoint_to_dict",
    "fan_out",
    "get_delivery",
    "get_endpoint",
    "list_deliveries",
    "list_endpoints",
    "rotate_secret",
    "send_test_event",
    "signing_secrets",
    "sweep",
    "update_endpoint",
    "validate_target_url",
]
