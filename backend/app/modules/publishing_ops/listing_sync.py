"""What a listing sync records, shared by the Celery task and the broker-down path.

No outbound platform adapter exists (Amazon publishes no write API for KDP
titles; the others are not built), so a sync can only record the attempt: the
listing goes to ``pending`` with ``last_sync_status = "sync_pending"`` and a
message saying so. It never becomes ``live`` here -- nothing was pushed.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import emit_event
from app.models.publishing import Listing, ListingStatus

EVENT_LISTING_STATUS_CHANGED = "publishing.listing.status_changed"
SYNC_PENDING = "sync_pending"

# Platforms with a real outbound adapter. Empty: see the module docstring. A
# platform is added here only together with the adapter that pushes to it.
SUPPORTED_PLATFORM_APIS: frozenset[str] = frozenset()


def _status_value(status: object) -> str:
    return str(getattr(status, "value", status))


async def record_sync_attempt(
    db: AsyncSession,
    listing: Listing,
    *,
    platform: str,
    org_id: uuid.UUID | None,
) -> tuple[str, str]:
    """Mark the listing ``sync_pending``; emit a status event if its status moved.

    Returns ``(sync_status, message)``.
    """
    old_status = _status_value(listing.status)
    message = (
        f"Platform sync for {platform} is not available: no adapter pushes listings to it. "
        "The listing is saved here and marked sync_pending; publish it from the platform's own dashboard."
    )

    listing.status = ListingStatus.PENDING
    listing.last_synced = datetime.now(UTC)
    data = dict(listing.listing_data or {})  # a copy, so the JSON change is seen
    data["last_sync_status"] = SYNC_PENDING
    data["last_sync_message"] = message
    listing.listing_data = data
    await db.flush()

    new_status = _status_value(listing.status)
    if org_id is not None and new_status != old_status:
        await emit_event(
            db,
            org_id,
            EVENT_LISTING_STATUS_CHANGED,
            {
                "listing_id": str(listing.id),
                "book_id": str(listing.book_id),
                "platform": platform,
                "old_status": old_status,
                "new_status": new_status,
                "sync_status": SYNC_PENDING,
            },
        )
    return SYNC_PENDING, message
