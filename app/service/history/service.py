"""Readings for a chosen period: a whole room (admin), or a batch (client)."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import Batch, SensorReading
from app.schemas.history import HistoryPage
from app.schemas.readings import ReadingOut
from app.service.errors import InvalidRequestError, NotFoundError

# --- Pure rules ----------------------------------------------------------------


def clip_to_batch(
    batch_start: datetime,
    batch_end: datetime | None,
    start: datetime | None,
    end: datetime | None,
) -> tuple[datetime, datetime | None]:
    """The part of [start, end) that lies inside the batch's span.

    A client only ever sees the room while their batch was in it, whatever
    period they ask for. A missing start/end means "from/until the batch's".
    The result may be empty (end <= start); the caller then returns nothing.
    """
    clipped_start = batch_start if start is None else max(start, batch_start)
    if batch_end is None:
        clipped_end = end
    elif end is None:
        clipped_end = batch_end
    else:
        clipped_end = min(end, batch_end)
    return clipped_start, clipped_end


def check_period(start: datetime | None, end: datetime | None) -> None:
    if start is not None and end is not None and end <= start:
        raise InvalidRequestError("end must be after start")


# --- Database --------------------------------------------------------------------


async def room_history(
    session: AsyncSession,
    room_number: int,
    start: datetime | None,
    end: datetime | None,
    limit: int,
    after_id: int | None = None,
) -> HistoryPage:
    """One page of the room's readings with start <= received_at < end."""
    page = HistoryPage(
        room_number=room_number,
        start=start,
        end=end,
        readings=[],
        next_after_id=None,
    )
    if start is not None and end is not None and end <= start:
        return page  # empty period

    stmt = select(SensorReading).where(SensorReading.room_number == room_number)
    if start is not None:
        stmt = stmt.where(SensorReading.received_at >= start)
    if end is not None:
        stmt = stmt.where(SensorReading.received_at < end)
    if after_id is not None:
        stmt = stmt.where(SensorReading.id > after_id)
    # Ids only grow, so they make a stable page cursor. One extra row tells
    # whether another page follows.
    stmt = stmt.order_by(SensorReading.id).limit(limit + 1)
    rows = list((await session.scalars(stmt)).all())

    page.readings = [ReadingOut.model_validate(r) for r in rows[:limit]]
    if len(rows) > limit:
        page.next_after_id = rows[limit - 1].id
    return page


async def client_batches(session: AsyncSession, client_id: int) -> list[Batch]:
    result = await session.scalars(
        select(Batch).where(Batch.client_id == client_id).order_by(Batch.start_at)
    )
    return list(result.all())


async def batch_history(
    session: AsyncSession,
    client_id: int,
    batch_id: int,
    start: datetime | None,
    end: datetime | None,
    limit: int,
    after_id: int | None = None,
) -> HistoryPage:
    batch = await session.get(Batch, batch_id)
    # Another client's batch looks exactly like a missing one: no hint it exists.
    if batch is None or batch.client_id != client_id:
        raise NotFoundError(f"Batch {batch_id} not found")
    clipped_start, clipped_end = clip_to_batch(batch.start_at, batch.end_at, start, end)
    return await room_history(
        session, batch.room_number, clipped_start, clipped_end, limit, after_id
    )
