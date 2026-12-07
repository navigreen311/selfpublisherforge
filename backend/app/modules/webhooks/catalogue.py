"""The webhook event catalogue: every event type an endpoint can subscribe to.

Mirrors the table in ``docs/webhooks.md``. Producers call
``app.core.events.emit_event(db, org_id, <type>, <payload>)`` in their own
module; this list is what the API offers for subscription and what the UI
shows. Endpoints may also subscribe to a prefix (``book.*``) or to ``*``.

``emitted_by`` names the package that owns the producer. Types emitted by a
package that has not merged yet are listed so receivers can subscribe ahead
of time; nothing is sent for them until their producer lands.
"""

from __future__ import annotations

import re
from typing import TypedDict

TEST_EVENT_TYPE = "webhook.test"


class EventTypeInfo(TypedDict):
    type: str
    description: str
    emitted_by: str
    payload: dict[str, str]


EVENT_CATALOGUE: tuple[EventTypeInfo, ...] = (
    {
        "type": "book.created",
        "description": "A book (and its manuscript) was created.",
        "emitted_by": "P-06 (ai_writing)",
        "payload": {"book_id": "uuid", "project_id": "uuid", "title": "string", "format": "string"},
    },
    {
        "type": "chapter.saved",
        "description": "A chapter was created or its title/content/order was saved.",
        "emitted_by": "P-06 (ai_writing)",
        "payload": {
            "book_id": "uuid",
            "chapter_id": "uuid",
            "title": "string",
            "word_count": "integer",
            "created": "boolean",
        },
    },
    {
        "type": "project.created",
        "description": "A project was created.",
        "emitted_by": "P-09 (projects)",
        "payload": {"project_id": "uuid", "title": "string", "type": "string"},
    },
    {
        "type": "project.updated",
        "description": "A project's fields changed.",
        "emitted_by": "P-09 (projects)",
        "payload": {"project_id": "uuid", "changed": "array of field names"},
    },
    {
        "type": "project.deleted",
        "description": "A project was deleted.",
        "emitted_by": "P-09 (projects)",
        "payload": {"project_id": "uuid"},
    },
    {
        "type": "publishing.export.completed",
        "description": "A book export (EPUB/PDF/DOCX) finished.",
        "emitted_by": "P-03 (publishing)",
        "payload": {"export_id": "uuid", "book_id": "uuid", "format": "string", "status": "string"},
    },
    {
        "type": "publishing.listing.status_changed",
        "description": "A store listing changed status (e.g. in_review -> live).",
        "emitted_by": "P-03 (publishing)",
        "payload": {
            "listing_id": "uuid",
            "book_id": "uuid",
            "platform": "string",
            "old_status": "string",
            "new_status": "string",
        },
    },
    {
        "type": "royalties.import.completed",
        "description": "A royalty report import finished.",
        "emitted_by": "P-05 (royalties)",
        "payload": {"import_id": "uuid", "platform": "string", "rows": "integer", "period": "string"},
    },
    {
        "type": "agent.task.completed",
        "description": "An agent task finished successfully.",
        "emitted_by": "P-02 (agents)",
        "payload": {"task_id": "uuid", "agent_id": "uuid", "task_type": "string"},
    },
    {
        "type": "agent.task.failed",
        "description": "An agent task failed.",
        "emitted_by": "P-02 (agents)",
        "payload": {"task_id": "uuid", "agent_id": "uuid", "task_type": "string", "error": "string"},
    },
    {
        "type": TEST_EVENT_TYPE,
        "description": "Sent by 'Send test event'. Always delivered to the chosen endpoint; never retried.",
        "emitted_by": "P-06 (webhooks)",
        "payload": {"message": "string", "endpoint_id": "uuid"},
    },
)

KNOWN_EVENT_TYPES = frozenset(e["type"] for e in EVENT_CATALOGUE)

# "*", "book.*", "publishing.listing.*", or an exact dotted type.
_PATTERN_RE = re.compile(r"^(\*|[a-z0-9_]{1,40}(\.[a-z0-9_]{1,40}){0,3}\.\*|[a-z0-9_]{1,40}(\.[a-z0-9_]{1,40}){1,3})$")


def is_valid_pattern(pattern: str) -> bool:
    return len(pattern) <= 100 and bool(_PATTERN_RE.match(pattern))


def matches(patterns: list[str] | None, event_type: str) -> bool:
    """True if ``event_type`` is selected by any of ``patterns``."""
    for pattern in patterns or []:
        if pattern == "*" or pattern == event_type:
            return True
        if pattern.endswith(".*") and event_type.startswith(pattern[:-1]):
            return True
    return False


__all__ = [
    "EVENT_CATALOGUE",
    "KNOWN_EVENT_TYPES",
    "TEST_EVENT_TYPE",
    "EventTypeInfo",
    "is_valid_pattern",
    "matches",
]
