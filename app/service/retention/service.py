"""Monthly partitions of sensor_reading, and archiving old months.

Archiving never changes or deletes a reading: a month is exported to a
gzip CSV (its SHA-256 is recorded), then its partition is detached from the
live table and renamed. The rows stay in the database, in that detached
table, until someone decides, outside this system, to drop it.
"""

import csv
import gzip
import hashlib
import io
import logging
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import ReadingArchive, SensorReading, UserAccount
from app.service import audit
from app.service.errors import ConflictError, InvalidRequestError, NotFoundError
from app.service.history.service import CSV_COLUMNS

logger = logging.getLogger(__name__)


def month_start(moment: datetime | date) -> date:
    return date(moment.year, moment.month, 1)


def add_months(month: date, count: int) -> date:
    index = month.year * 12 + month.month - 1 + count
    return date(index // 12, index % 12 + 1, 1)


def partition_name(month: date) -> str:
    return f"sensor_reading_y{month.year:04d}m{month.month:02d}"


def archived_name(month: date) -> str:
    return f"sensor_reading_archived_y{month.year:04d}m{month.month:02d}"


def _bound(month: date) -> str:
    return f"{month.isoformat()} 00:00:00+00"


async def _attached(session: AsyncSession, name: str) -> bool:
    found = await session.scalar(
        text(
            "SELECT 1 FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "JOIN pg_class p ON p.oid = i.inhparent "
            "WHERE p.relname = 'sensor_reading' AND c.relname = :name"
        ),
        {"name": name},
    )
    return found is not None


async def ensure_partitions(
    session: AsyncSession, now: datetime, months_ahead: int = 2
) -> list[str]:
    """Create this month's partition and the next ones, so readings never
    land in the default partition (a month can't get its own partition
    while the default holds rows for it)."""
    created = []
    for offset in range(months_ahead + 1):
        month = add_months(month_start(now), offset)
        name = partition_name(month)
        if await session.scalar(text("SELECT to_regclass(:n)"), {"n": name}):
            continue
        # Names and bounds come from dates, never from user input.
        await session.execute(
            text(
                f"CREATE TABLE {name} PARTITION OF sensor_reading "
                f"FOR VALUES FROM ('{_bound(month)}') "
                f"TO ('{_bound(add_months(month, 1))}')"
            )
        )
        created.append(name)
    await session.commit()
    if created:
        logger.info("created partitions %s", ", ".join(created))
    return created


async def archive_month(
    session: AsyncSession,
    month: date,
    out_dir: Path,
    actor: UserAccount | None,
    now: datetime,
) -> ReadingArchive:
    month = month_start(month)
    if add_months(month, 1) > month_start(now):
        raise InvalidRequestError("only a month that has fully passed can be archived")
    if await session.scalar(
        select(ReadingArchive.id).where(ReadingArchive.month == month)
    ):
        raise ConflictError(f"{month:%Y-%m} is already archived")
    name = partition_name(month)
    if not await _attached(session, name):
        raise NotFoundError(f"no partition for {month:%Y-%m}")

    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"readings-{month:%Y-%m}.csv.gz"
    end = datetime(add_months(month, 1).year, add_months(month, 1).month, 1, tzinfo=UTC)
    start = datetime(month.year, month.month, 1, tzinfo=UTC)
    rows = 0
    text_buffer = io.StringIO()
    writer = csv.writer(text_buffer, lineterminator="\n")
    # mtime=0: the same rows always give the same file, and the same checksum.
    with path.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
        writer.writerow(CSV_COLUMNS)
        result = await session.stream_scalars(
            select(SensorReading)
            .where(SensorReading.received_at >= start, SensorReading.received_at < end)
            .order_by(SensorReading.received_at, SensorReading.id)
            .execution_options(yield_per=1000)
        )
        async for reading in result:
            writer.writerow(
                [
                    v.isoformat() if isinstance(v, datetime) else v
                    for v in (getattr(reading, c) for c in CSV_COLUMNS)
                ]
            )
            rows += 1
            if text_buffer.tell() > 1 << 20:
                gz.write(text_buffer.getvalue().encode())
                text_buffer.seek(0)
                text_buffer.truncate()
        gz.write(text_buffer.getvalue().encode())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()

    detached = archived_name(month)
    await session.execute(text(f"ALTER TABLE sensor_reading DETACH PARTITION {name}"))
    await session.execute(text(f"ALTER TABLE {name} RENAME TO {detached}"))
    archive = ReadingArchive(
        month=month,
        file_path=str(path),
        row_count=rows,
        sha256=digest,
        detached_table=detached,
        archived_at=now,
        archived_by=actor.id if actor else None,
    )
    session.add(archive)
    await session.flush()
    audit.record(
        session,
        actor=actor,
        actor_label=None if actor else "cli",
        action="readings.archive",
        target_type="month",
        target_id=f"{month:%Y-%m}",
        details={"file": str(path), "rows": rows, "sha256": digest},
        at=now,
    )
    await session.commit()
    logger.info("archived %s: %s rows to %s", f"{month:%Y-%m}", rows, path)
    return archive


async def list_archives(session: AsyncSession) -> list[ReadingArchive]:
    result = await session.scalars(
        select(ReadingArchive).order_by(ReadingArchive.month)
    )
    return list(result.all())
