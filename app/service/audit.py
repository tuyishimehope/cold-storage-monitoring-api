"""The audit log: who changed what, and when.

`record` adds the event to the caller's transaction, so the change and its
audit entry are committed together or not at all.
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import AuditEvent, UserAccount


def record(
    session: AsyncSession,
    *,
    actor: UserAccount | None,
    action: str,
    target_type: str,
    target_id: object,
    details: dict[str, Any] | None = None,
    actor_label: str | None = None,
    at: datetime | None = None,
) -> None:
    session.add(
        AuditEvent(
            at=at or datetime.now(UTC),
            actor_id=actor.id if actor else None,
            actor_label=actor_label or (actor.email if actor else None),
            action=action,
            target_type=target_type,
            target_id=str(target_id),
            details=details or {},
        )
    )


async def list_events(
    session: AsyncSession,
    target_type: str | None,
    target_id: str | None,
    limit: int,
) -> list[AuditEvent]:
    stmt = select(AuditEvent).order_by(AuditEvent.at.desc(), AuditEvent.id.desc())
    if target_type is not None:
        stmt = stmt.where(AuditEvent.target_type == target_type)
    if target_id is not None:
        stmt = stmt.where(AuditEvent.target_id == target_id)
    return list((await session.scalars(stmt.limit(limit))).all())
