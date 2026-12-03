"""Readings for a chosen period: a whole room (admin), or a batch (client)."""

import csv
import io
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime

from sqlalchemy import Select, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import Batch, ReadingArchive, SensorReading
from app.schemas.history import Bucket, HistoryPage, HistorySummary, SummaryRow
from app.schemas.readings import ReadingOut
from app.service.errors import InvalidRequestError
from app.service.reports.service import get_batch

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


def _period[*Ts](
    stmt: Select[*Ts], start: datetime | None, end: datetime | None
) -> Select[*Ts]:
    if start is not None:
        stmt = stmt.where(SensorReading.received_at >= start)
    if end is not None:
        stmt = stmt.where(SensorReading.received_at < end)
    return stmt


async def archived_months(
    session: AsyncSession, start: datetime | None, end: datetime | None
) -> list[date]:
    """Archived months that overlap [start, end)."""
    stmt = select(ReadingArchive.month).order_by(ReadingArchive.month)
    months = list((await session.scalars(stmt)).all())
    return [
        m
        for m in months
        if (end is None or datetime(m.year, m.month, 1, tzinfo=UTC) < end)
        and (start is None or month_end(m) > start)
    ]


def month_end(month: date) -> datetime:
    year, number = (
        (month.year + 1, 1) if month.month == 12 else (month.year, month.month + 1)
    )
    return datetime(year, number, 1, tzinfo=UTC)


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

    stmt = _period(
        select(SensorReading).where(SensorReading.room_number == room_number),
        start,
        end,
    )
    if after_id is not None:
        stmt = stmt.where(SensorReading.id > after_id)
    # Ids only grow, so they make a stable page cursor. One extra row tells
    # whether another page follows.
    stmt = stmt.order_by(SensorReading.id).limit(limit + 1)
    rows = list((await session.scalars(stmt)).all())

    page.readings = [ReadingOut.model_validate(r) for r in rows[:limit]]
    if len(rows) > limit:
        page.next_after_id = rows[limit - 1].id
    page.archived_months = await archived_months(session, start, end)
    return page


async def room_summary(
    session: AsyncSession,
    room_number: int,
    start: datetime | None,
    end: datetime | None,
    bucket: Bucket,
) -> HistorySummary:
    """Min, max and average per hour or day (UTC) and sensor type: enough
    for a chart over months without paging through every reading."""
    summary = HistorySummary(
        room_number=room_number, start=start, end=end, bucket=bucket, rows=[]
    )
    if start is not None and end is not None and end <= start:
        return summary
    # Inlined (bucket is a checked enum): GROUP BY must see the very same
    # expression as SELECT, which two separate bind parameters are not.
    bucket_start = func.date_trunc(
        literal_column(f"'{bucket.value}'"),
        SensorReading.received_at,
        literal_column("'UTC'"),
    ).label("bucket_start")
    stmt = _period(
        select(
            bucket_start,
            SensorReading.type_of_sensor,
            func.count(SensorReading.id),
            func.min(SensorReading.temperature),
            func.max(SensorReading.temperature),
            func.avg(SensorReading.temperature),
        ).where(SensorReading.room_number == room_number),
        start,
        end,
    )
    stmt = stmt.group_by(bucket_start, SensorReading.type_of_sensor).order_by(
        bucket_start, SensorReading.type_of_sensor
    )
    summary.rows = [
        SummaryRow(
            bucket_start=at,
            type_of_sensor=kind,
            readings=count,
            min=low,
            max=high,
            average=round(float(average), 3),
        )
        for at, kind, count, low, high, average in (await session.execute(stmt)).all()
    ]
    summary.archived_months = await archived_months(session, start, end)
    return summary


CSV_COLUMNS = [
    "id",
    "received_at",
    "sensor_time",
    "sensor_id",
    "type_of_sensor",
    "room_number",
    "sensor_position",
    "temperature",
    "raw_temperature",
    "calibration_offset_c",
    "battery_pct",
    "signal_dbm",
]


async def room_csv(
    session: AsyncSession,
    room_number: int,
    start: datetime | None,
    end: datetime | None,
) -> AsyncIterator[str]:
    """Every reading in the period as CSV lines, streamed from the database
    so a long period never sits in memory."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")

    def line(values: list[object]) -> str:
        buffer.seek(0)
        buffer.truncate()
        writer.writerow(values)
        return buffer.getvalue()

    yield line(list(CSV_COLUMNS))
    if start is not None and end is not None and end <= start:
        return
    stmt = _period(
        select(SensorReading).where(SensorReading.room_number == room_number),
        start,
        end,
    ).order_by(SensorReading.received_at, SensorReading.id)
    result = await session.stream_scalars(stmt.execution_options(yield_per=1000))
    async for reading in result:
        yield line(
            [
                v.isoformat() if isinstance(v, datetime) else v
                for v in (getattr(reading, c) for c in CSV_COLUMNS)
            ]
        )


async def client_batches(session: AsyncSession, client_id: int) -> list[Batch]:
    result = await session.scalars(
        select(Batch).where(Batch.client_id == client_id).order_by(Batch.start_at)
    )
    return list(result.all())


async def batch_period(
    session: AsyncSession,
    client_id: int,
    batch_id: int,
    start: datetime | None,
    end: datetime | None,
) -> tuple[int, datetime, datetime | None]:
    """The batch's room and the asked period clipped to the batch's stay."""
    batch = await get_batch(session, batch_id, client_id)
    clipped_start, clipped_end = clip_to_batch(batch.start_at, batch.end_at, start, end)
    return batch.room_number, clipped_start, clipped_end


async def batch_history(
    session: AsyncSession,
    client_id: int,
    batch_id: int,
    start: datetime | None,
    end: datetime | None,
    limit: int,
    after_id: int | None = None,
) -> HistoryPage:
    room, clipped_start, clipped_end = await batch_period(
        session, client_id, batch_id, start, end
    )
    return await room_history(
        session, room, clipped_start, clipped_end, limit, after_id
    )
