"""ARC copy delivery and reminders, sent by email (P-18, T-041).

"Send" used to flip recipients to SENT without sending anything. It now sends
one email per recipient through the existing email path
(``notifications.email_channel.send_email``, SMTP), and a recipient becomes
SENT only when the mail server accepted the message. A rejected message
leaves the recipient FAILED (retried by the next send). With no mail server
configured nothing is attempted and the call answers 503, so the UI can never
show copies as sent that were not.

All author-supplied text is HTML-escaped; only http(s) download links are
included.
"""

from __future__ import annotations

import html
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from app.config import get_settings
from app.core.exceptions import AppException
from app.models.marketing import (
    ARCCampaign,
    ARCCampaignStatus,
    ARCRecipient,
    ARCRecipientStatus,
)
from app.modules.notifications import email_channel

logger = logging.getLogger(__name__)

MAX_CUSTOM_MESSAGE = 5000
_SENDABLE = (ARCRecipientStatus.PENDING, ARCRecipientStatus.FAILED)
_REMINDABLE = (ARCRecipientStatus.SENT, ARCRecipientStatus.DELIVERED)


@dataclass
class DeliveryReport:
    attempted: int = 0
    sent: int = 0
    failed: list[dict[str, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"attempted": self.attempted, "sent": self.sent, "failed": self.failed}


def email_configured() -> bool:
    return bool(get_settings().SMTP_HOST)


def require_email() -> None:
    if not email_configured():
        raise AppException(
            status_code=503,
            code="EMAIL_NOT_CONFIGURED",
            message=(
                "Email delivery is not configured (SMTP_HOST is empty), so no ARC email was sent "
                "and no recipient was marked as sent."
            ),
        )


def _safe_link(url: str | None) -> str | None:
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return url.strip()


def _subject(text: str) -> str:
    # A campaign name must not be able to add mail headers.
    return " ".join(text.split())[:200]


def _paragraphs(text: str) -> str:
    return "".join(f"<p>{html.escape(p)}</p>" for p in text.strip().split("\n\n") if p.strip())


def build_copy_email(
    campaign: ARCCampaign, recipient: ARCRecipient, custom_message: str | None
) -> tuple[str, str, str]:
    """Return (subject, html, text) for one ARC copy."""
    subject = _subject(f"Advance review copy: {campaign.name}")
    link = _safe_link(campaign.book_file_url)
    message = (custom_message or campaign.cover_letter or "").strip()[:MAX_CUSTOM_MESSAGE]
    deadline = campaign.deadline.strftime("%d %B %Y") if campaign.deadline else None

    parts_html = [f"<p>Hi {html.escape(recipient.name)},</p>"]
    parts_text = [f"Hi {recipient.name},", ""]
    if message:
        parts_html.append(_paragraphs(message))
        parts_text += [message, ""]
    if link:
        parts_html.append(f'<p><a href="{html.escape(link, quote=True)}">Download your copy</a></p>')
        parts_text += [f"Download your copy: {link}", ""]
    if deadline:
        parts_html.append(f"<p>We would love your review by {html.escape(deadline)}.</p>")
        parts_text += [f"We would love your review by {deadline}.", ""]
    return subject, "".join(parts_html), "\n".join(parts_text)


def build_reminder_email(
    campaign: ARCCampaign, recipient: ARCRecipient, custom_message: str | None
) -> tuple[str, str, str]:
    subject = _subject(f"Reminder: your review of {campaign.name}")
    message = (custom_message or "").strip()[:MAX_CUSTOM_MESSAGE]
    deadline = campaign.deadline.strftime("%d %B %Y") if campaign.deadline else None
    parts_html = [
        f"<p>Hi {html.escape(recipient.name)},</p>",
        f"<p>A friendly reminder about the advance copy of {html.escape(campaign.name)}.</p>",
    ]
    parts_text = [f"Hi {recipient.name},", "", f"A friendly reminder about the advance copy of {campaign.name}.", ""]
    if message:
        parts_html.append(_paragraphs(message))
        parts_text += [message, ""]
    if deadline:
        parts_html.append(f"<p>Reviews are due by {html.escape(deadline)}.</p>")
        parts_text += [f"Reviews are due by {deadline}.", ""]
    return subject, "".join(parts_html), "\n".join(parts_text)


async def send_copies(
    campaign: ARCCampaign,
    recipient_ids: list[uuid.UUID] | None,
    custom_message: str | None,
) -> DeliveryReport:
    """Email the copy to each selected PENDING/FAILED recipient."""
    require_email()
    report = DeliveryReport()
    now = datetime.now(UTC)
    wanted = set(recipient_ids) if recipient_ids else None
    for recipient in campaign.recipients:
        if wanted is not None and recipient.id not in wanted:
            continue
        if recipient.status not in _SENDABLE:
            continue
        report.attempted += 1
        subject, body_html, body_text = build_copy_email(campaign, recipient, custom_message)
        ok = await email_channel.send_email(recipient.email, subject, body_html, body_text)
        if ok:
            recipient.status = ARCRecipientStatus.SENT
            recipient.sent_at = now
            report.sent += 1
        else:
            recipient.status = ARCRecipientStatus.FAILED
            report.failed.append({"recipient_id": str(recipient.id), "email": recipient.email})

    campaign.sent_copies = (campaign.sent_copies or 0) + report.sent
    still_to_send = [r for r in campaign.recipients if r.status in _SENDABLE]
    if report.sent or campaign.sent_copies:
        campaign.status = ARCCampaignStatus.ACTIVE if still_to_send else ARCCampaignStatus.COMPLETED
    return report


async def send_reminders(campaign: ARCCampaign, custom_message: str | None) -> DeliveryReport:
    """Email a reminder to each recipient who has the copy but has not reviewed."""
    require_email()
    report = DeliveryReport()
    now = datetime.now(UTC).isoformat()
    log: list[dict[str, Any]] = []
    for recipient in campaign.recipients:
        if recipient.status not in _REMINDABLE:
            continue
        report.attempted += 1
        subject, body_html, body_text = build_reminder_email(campaign, recipient, custom_message)
        ok = await email_channel.send_email(recipient.email, subject, body_html, body_text)
        if ok:
            report.sent += 1
            log.append({"recipient_id": str(recipient.id), "sent_at": now})
        else:
            report.failed.append({"recipient_id": str(recipient.id), "email": recipient.email})
    if log:
        settings = dict(campaign.settings or {})
        settings["reminders"] = list(settings.get("reminders") or []) + log
        campaign.settings = settings
    return report
