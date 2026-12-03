"""Settings service: webhooks.

Moved verbatim from app/modules/settings/service.py by the P-00 settings split.
"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession


async def list_webhooks(db: AsyncSession, org_id: UUID) -> list[dict]:
    """List all webhooks for organization."""
    # Mock data - in production, query Webhook model
    return [
        {
            "id": uuid4(),
            "url": "https://example.com/webhook",
            "events": ["book.published", "book.updated"],
            "status": "active",
            "last_delivery_at": datetime.now(UTC),
            "last_response_code": 200,
            "created_at": datetime.now(UTC),
        },
    ]


async def create_webhook(db: AsyncSession, org_id: UUID, data: dict) -> dict:
    """Create a new webhook."""
    # Mock implementation - in production, create Webhook record
    webhook_id = uuid4()
    return {
        "id": webhook_id,
        "url": data["url"],
        "events": data["events"],
        "status": "active",
        "last_delivery_at": None,
        "last_response_code": None,
        "created_at": datetime.now(UTC),
    }


async def update_webhook(db: AsyncSession, org_id: UUID, webhook_id: UUID, data: dict) -> dict:
    """Update a webhook."""
    # Mock implementation - in production, update Webhook record
    return {
        "id": webhook_id,
        "url": data.get("url", "https://example.com/webhook"),
        "events": data.get("events", ["book.published"]),
        "status": data.get("status", "active"),
        "last_delivery_at": datetime.now(UTC),
        "last_response_code": 200,
        "created_at": datetime.now(UTC),
    }


async def delete_webhook(db: AsyncSession, org_id: UUID, webhook_id: UUID) -> dict:
    """Delete a webhook."""
    # Mock implementation - in production, soft delete Webhook record
    return {"message": "Webhook deleted successfully"}


async def test_webhook(db: AsyncSession, org_id: UUID, webhook_id: UUID) -> dict:
    """Test a webhook by sending a test payload."""
    # Mock implementation - in production, send actual HTTP request
    return {
        "success": True,
        "status_code": 200,
        "response_time_ms": 123,
    }
