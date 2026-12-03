"""Platform-wide tables owned by the backbone (P-00): audit log and event outbox.

Neither table derives from ``BaseModel``: both are append-style logs, so they
have no ``updated_at``/``deleted_at``, and neither is a ``TenantModel``. They
carry an ``org_id`` for filtering, deliberately WITHOUT a foreign key: an
audit trail (and an undelivered event) must outlive the organization it
describes, and a cascading delete would erase exactly the evidence an audit
log exists to keep. Readers filter by ``org_id`` explicitly.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Index, String, event, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.database import Base


class AuditLogImmutableError(RuntimeError):
    """Raised when code tries to change or delete a platform_audit_log row."""


class PlatformAuditLog(Base):
    """Append-only, hash-chained record of security-relevant actions.

    Append-only is enforced twice: by a Postgres trigger created in the
    migration (rejects UPDATE, DELETE and TRUNCATE), and by ORM listeners
    below so SQLite-backed tests and any ORM code path fail the same way.

    Each row's ``hash`` is SHA-256 over its own canonical content plus the
    previous row's hash (``prev_hash``), in ``seq`` order. Editing or removing
    any row breaks every hash after it; ``app.core.audit.verify_chain``
    recomputes the chain.
    """

    __tablename__ = "platform_audit_log"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    # Position in the chain. Assigned by record_audit under a lock, unique.
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True)
    org_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    target_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # "metadata" is reserved on declarative classes, hence the attribute name.
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    prev_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)

    __table_args__ = (Index("ix_platform_audit_log_org_created", "org_id", "created_at"),)


class PlatformEvent(Base):
    """Transactional outbox of domain events (``app.core.events.emit_event``).

    A row is written in the same transaction as the change it describes, so
    an event exists if and only if its change committed. Delivery (webhooks,
    fan-out) is P-06's job: it reads undispatched rows and sets
    ``dispatched_at``.
    """

    __tablename__ = "platform_events"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    org_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_platform_events_pending", "dispatched_at", "created_at"),)


# ---------------------------------------------------------------------------
# ORM-level append-only enforcement for platform_audit_log
# ---------------------------------------------------------------------------


@event.listens_for(Session, "before_flush")
def _refuse_audit_mutation(session: Session, flush_context: Any, instances: Any) -> None:
    for obj in session.deleted:
        if isinstance(obj, PlatformAuditLog):
            raise AuditLogImmutableError("platform_audit_log is append-only: rows cannot be deleted")
    for obj in session.dirty:
        if isinstance(obj, PlatformAuditLog) and session.is_modified(obj, include_collections=False):
            raise AuditLogImmutableError("platform_audit_log is append-only: rows cannot be modified")


@event.listens_for(Session, "do_orm_execute")
def _refuse_audit_dml(execute_state: Any) -> None:
    if not (execute_state.is_update or execute_state.is_delete):
        return
    target = getattr(execute_state.statement, "table", None)
    if getattr(target, "name", None) == PlatformAuditLog.__tablename__:
        raise AuditLogImmutableError("platform_audit_log is append-only: UPDATE/DELETE statements are refused")


__all__ = ["AuditLogImmutableError", "PlatformAuditLog", "PlatformEvent"]
